"""Chat tomoni: kirish, chat sahifasi, xabar yuborish/o'chirish, fayl berish."""
import os
import re

from django.conf import settings
from django.http import Http404, JsonResponse, StreamingHttpResponse, FileResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.utils.http import url_has_allowed_host_and_scheme, content_disposition_header
from django.views.decorators.http import require_http_methods, require_POST

from . import security as sec
from .auth import SESSION_HOURS, chat_login_required, load_auth, wants_json
from .models import ChatSession, Message, Password, Sticker, StoredFile
from .services import (UploadError, create_message, kick_sessions, remove_message, save_file_row, store_upload)

LOGIN_RATE_MAX = int(os.environ.get("LOGIN_RATE_MAX", "10"))  # sinov uchun oshirish mumkin; standart 10
EMOJIS = ("😀 😄 😁 😂 🤣 😊 😍 😘 😎 🤔 😅 😢 😭 😡 🥳 😴 🙌 👍 👎 👏 🙏 💪 👌 ✌️ 🤝 👋 ❤️ 🧡 💛 💚 💙 💜 "
          "🔥 ✨ 🎉 🎂 🎁 🌹 ☀️ 🌙 ⭐ 🍕 🍔 ☕ 🍉 ⚽ 🎵 🚀 💯 ✅ ❌ 👀 🤗 😇 🤩 😉 🙂 🙃 🤯 😱 🥰 😋 🤤").split()


def flash(request, text, kind="ok"):
    request.session["flash"] = request.session.get("flash", []) + [[kind, text]]


def render_page(request, template, ctx=None, status=200):
    ctx = dict(ctx or {})
    ctx["flashes"] = request.session.pop("flash", [])
    return render(request, template, ctx, status=status)


# ---------------- Kirish / chiqish / tema ----------------
@require_http_methods(["GET", "POST"])
def login_view(request):
    if request.method == "GET" and load_auth(request.session.get("sid")):
        return redirect("chat")
    ctx = {"error": "", "name": "", "changed": request.GET.get("changed")}

    if request.method == "POST":
        ip = sec.client_ip(request)
        raw_name = request.POST.get("name", "")
        ctx["name"] = raw_name[:32]
        if sec.hit_limit("login:" + ip, LOGIN_RATE_MAX, 15 * 60):
            sec.audit("-", "login_ratelimit", "Urinishlar chegarasi oshdi", ip)
            ctx["error"] = "Juda ko'p urinish. 15 daqiqadan keyin qayta urining"
            return render(request, "chat/login.html", ctx, status=429)
        password = request.POST.get("password", "")
        # 1) Avval parol tekshiriladi (rol shu orqali aniqlanadi)
        row = None
        if password and len(password) <= 128:
            row = Password.objects.filter(lookup=sec.lookup_of(password)).first()
        match = sec.check_with_timing(password, row)
        if not row or not match or row.blocked or row.expired:
            sec.audit("-", "login_fail", "bloklangan yoki muddati tugagan" if row and match else "noto'g'ri parol", ip)
            ctx["error"] = "Parol noto'g'ri yoki muddati tugagan"
            return render(request, "chat/login.html", ctx, status=401)
        # 2) Keyin rolga qarab ism talabi
        name = sec.clean_name(raw_name)
        err = None
        if row.role == "admin":
            if not name:
                name = "Admin"
            elif not sec.valid_name(name):
                err = "Ism 2–32 belgidan iborat bo'lishi va < > belgilarisiz bo'lishi kerak"
        elif not name:
            err = "Ismingizni kiriting"  # sessiya YARATILMAYDI
        elif not sec.valid_name(name):
            err = "Ism 2–32 belgidan iborat bo'lishi va < > belgilarisiz bo'lishi kerak"
        if err:
            sec.audit("-", "login_fail", f"parol #{row.id}: ism xatosi", ip)
            ctx["error"] = err
            return render(request, "chat/login.html", ctx, status=400)

        s = ChatSession.objects.create(name=name, password=row)
        request.session.cycle_key()
        request.session["sid"] = s.id
        request.session.set_expiry(SESSION_HOURS * 3600)
        sec.audit(name, "login_ok", f"rol={row.role}, parol #{row.id}, sessiya #{s.id}", ip)
        return redirect("panel_dashboard" if row.role == "admin" else "chat")
    return render(request, "chat/login.html", ctx)


@require_POST
def logout_view(request):
    sid = request.session.get("sid")
    auth = load_auth(sid)
    if auth:
        ChatSession.objects.filter(pk=sid).update(revoked=True)
        sec.audit(auth.name, "logout", f"sessiya #{sid}", sec.client_ip(request))
        kick_sessions([sid], None)
    request.session.flush()
    return redirect("login")


@require_POST
def theme_view(request):
    """Tema JavaScriptsiz: tugma kichik POST formasi, tanlov cookie'da."""
    t = request.POST.get("theme")
    nxt = request.POST.get("next", "/")
    if not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}) or not nxt.startswith("/"):
        nxt = "/"
    resp = redirect(nxt)
    if t in ("dark", "light"):
        resp.set_cookie("theme", t, max_age=365 * 86400, samesite="Lax", httponly=True, secure=not settings.DEBUG)
    return resp


# ---------------- Chat ----------------
def message_page(before=None):
    qs = Message.objects.select_related("file", "sticker")
    if before:
        qs = qs.filter(pk__lt=before)
    rows = list(qs.order_by("-id")[:51])
    return rows[:50][::-1], len(rows) > 50


@chat_login_required
def chat_view(request):
    try:
        before = int(request.GET.get("before", "")) or None
    except ValueError:
        before = None
    msgs, has_more = message_page(before)
    return render_page(request, "chat/chat.html", {
        "me": request.chat, "me_sid": request.chat.sid, "messages": msgs, "has_more": has_more,
        "oldest": msgs[0].id if msgs else None, "is_older_page": bool(before),
        "stickers": Sticker.objects.order_by("-id"), "emojis": EMOJIS,
        "max_message_len": sec.max_message_len(),
    })


@chat_login_required
def history_view(request):
    """?before=ID: eski xabarlar sahifasi; ?after=ID: qayta ulanishda o'tkazib yuborilgan yangi xabarlar."""
    qs = Message.objects.select_related("file", "sticker")
    try:
        if request.GET.get("after"):
            msgs = list(qs.filter(pk__gt=int(request.GET["after"])).order_by("id")[:100])
            has_more = False
        else:
            msgs, has_more = message_page(int(request.GET.get("before", "")))
    except ValueError:
        return JsonResponse({"ok": False}, status=400)
    html = "".join(render_to_string("chat/_message.html", {"m": m, "me_sid": request.chat.sid}) for m in msgs)
    return JsonResponse({"ok": True, "html": html, "has_more": has_more, "oldest": msgs[0].id if msgs else None})


def _reply(request, ok, error="", status=200):
    if wants_json(request):
        return JsonResponse({"ok": ok, "error": error}, status=status if not ok else 200)
    if error:
        flash(request, error, "err")
    return redirect("chat")


@require_POST
@chat_login_required
def send_view(request):
    a = request.chat
    if a.muted:
        return _reply(request, False, "Siz ovozsiz qilingansiz" + (f": {a.mute_reason}" if a.mute_reason else ""), 403)
    try:
        f = request.FILES.get("file")
        text_raw = request.POST.get("text", "")
        if f:
            voice = request.GET.get("kind") == "voice"
            allowed = sec.allowed_exts()
            exts = [e for e in sec.VOICE_EXTS if sec.ext_allowed(allowed, e)] if voice else allowed
            info = store_upload(f, settings.UPLOAD_DIR, exts, sec.max_file_bytes())
            caption = "" if voice else (sec.clean_text(text_raw, 500) or "")
            create_message(a, "voice" if voice else "file", caption, file=save_file_row(info, a))
        elif request.POST.get("sticker"):
            st = Sticker.objects.filter(pk=request.POST["sticker"]).first() if request.POST["sticker"].isdigit() else None
            if not st:
                raise UploadError("Stiker topilmadi")
            create_message(a, "sticker", sticker=st)
        else:
            emoji = request.POST.get("emoji", "")
            if emoji and emoji not in EMOJIS:
                emoji = ""
            text = sec.clean_text(text_raw + emoji, sec.max_message_len())
            if not text:
                return _reply(request, False, f"Xabar 1–{sec.max_message_len()} belgi bo'lishi kerak", 400)
            create_message(a, "text", text)
    except UploadError as e:
        return _reply(request, False, str(e), 400)
    return _reply(request, True)


@require_POST
@chat_login_required
def delete_view(request, pk):
    m = Message.objects.filter(pk=pk).first()
    if not m or m.session_id != request.chat.sid or m.deleted:
        return _reply(request, False, "O'chirib bo'lmaydi", 403)
    remove_message(pk)
    return _reply(request, True)


@chat_login_required
def ice_view(request):
    return JsonResponse({"iceServers": sec.ice_servers(request.chat.sid),
                         "hasTurn": any(u.startswith(("turn:", "turns:")) for s in sec.ice_servers(0) for u in s["urls"]),
                         "me": {"sid": request.chat.sid, "name": request.chat.name}})


# ---------------- Yuklangan fayllarni berish (faqat kirganlarga) ----------------
def _range_iter(path, start, end, chunk=64 * 1024):
    with open(path, "rb") as f:
        f.seek(start)
        left = end - start + 1
        while left > 0:
            data = f.read(min(chunk, left))
            if not data:
                break
            left -= len(data)
            yield data


def serve_stored(request, directory, name, download_name=None):
    if not sec.STORED_RE.match(name):
        raise Http404
    path = directory / name
    if not path.is_file():
        raise Http404
    mime = sec.MIME_BY_EXT.get(sec.ext_of(name), "application/octet-stream")
    size = path.stat().st_size
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", request.headers.get("Range", ""))
    if m and (m.group(1) or m.group(2)):  # Safari audio/video uchun Range qo'llab-quvvatlanadi
        if m.group(1):
            start, end = int(m.group(1)), int(m.group(2)) if m.group(2) else size - 1
        else:
            start, end = max(0, size - int(m.group(2))), size - 1
        end = min(end, size - 1)
        if start > end:
            from django.http import HttpResponse
            return HttpResponse(status=416, headers={"Content-Range": f"bytes */{size}"})
        resp = StreamingHttpResponse(_range_iter(path, start, end), status=206, content_type=mime)
        resp["Content-Range"] = f"bytes {start}-{end}/{size}"
        resp["Content-Length"] = str(end - start + 1)
    else:
        resp = FileResponse(open(path, "rb"), content_type=mime)
        resp["Content-Length"] = str(size)
    resp["Accept-Ranges"] = "bytes"
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Content-Security-Policy"] = "sandbox"
    resp["Cache-Control"] = "private, max-age=86400"
    if not mime.startswith(("image/", "audio/", "video/")):  # pdf/txt/zip/ofis/.bin: faqat yuklab olish
        resp["Content-Disposition"] = content_disposition_header(True, sec.sanitize_filename(download_name or name))
    return resp


@chat_login_required
def upload_view(request, name):
    f = StoredFile.objects.filter(stored_name=name).first()
    return serve_stored(request, settings.UPLOAD_DIR, name, f.original_name if f else None)


@chat_login_required
def sticker_view(request, name):
    return serve_stored(request, settings.STICKER_DIR, name)
