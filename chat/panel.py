"""Boshqaruv paneli (Django admin EMAS: o'zimizning dizaynimizdagi sahifalar, JavaScriptsiz).
Foydalanuvchilar: faqat block/unblock, kick, mute/unmute. Parollar, xabarlar, stikerlar, fayllar: to'liq CRUD.
Sozlamalar: ko'rish va o'zgartirish. Audit jurnali: faqat o'qiladi."""
import os

from django.contrib.auth.hashers import make_password
from django.conf import settings
from django.db.models import Sum
from django.http import Http404, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.http import require_POST, require_http_methods, require_safe
from datetime import timedelta

from . import security as sec
from .auth import SESSION_HOURS, admin_required
from .consumers import ONLINE
from .forms import (AdminMessageForm, FileForm, ImageForm, NameForm, PasswordForm, RolePasswordForm,
                    SettingsForm, StickerCreateForm)
from .models import AuditEntry, ChatSession, Message, Password, Setting, Sticker, StoredFile
from .services import (UploadError, create_message, delete_stored_file, kick_sessions, kill_password_sessions,
                       presence_refresh, push_update, remove_message, save_file_row, store_upload, group_send)
from .views import flash, render_page


def page(request, template, active, **ctx):
    return render_page(request, template, {"me": request.chat, "active": active, **ctx})


def form_page(request, active, title, form, back, submit="Saqlash", multipart=False, note=None, status=200):
    return page(request, "chat/panel/form.html", active, title=title, form=form, back=back, submit=submit,
                multipart=multipart, note=note, status=status) if status == 200 else \
        render_page(request, "chat/panel/form.html", {"me": request.chat, "active": active, "title": title, "form": form,
                                                       "back": back, "submit": submit, "multipart": multipart, "note": note}, status)


def confirm_page(request, active, text, back, label="O'chirish"):
    return page(request, "chat/panel/confirm.html", active, text=text, back=back, label=label)


def ip(request):
    return sec.client_ip(request)


# ---------------- Statistika ----------------
@admin_required
def dashboard(request):
    return page(request, "chat/panel/dashboard.html", "dashboard", stats={
        "online": len(ONLINE), "messages": Message.objects.filter(deleted=False).count(),
        "files": StoredFile.objects.count(), "bytes": StoredFile.objects.aggregate(s=Sum("size"))["s"] or 0,
        "stickers": Sticker.objects.count(), "passwords": Password.objects.count()})


# ---------------- Rol parollari ----------------
@admin_required
@require_http_methods(["GET", "POST"])
def roles(request):
    a = request.chat
    admin_row = Password.objects.get(pk=a.pid)
    shared = Password.objects.filter(is_shared=True, role="user").first()
    bound = {}
    if request.method == "POST":
        role = request.POST.get("role")
        if role not in ("admin", "user"):
            raise Http404
        form = RolePasswordForm(request.POST, role=role, target=admin_row if role == "admin" else shared)
        if form.is_valid():
            pw = form.cleaned_data["password"]
            if role == "admin":
                admin_row.hash, admin_row.lookup = make_password(pw), sec.lookup_of(pw)
                admin_row.save()
                sec.audit(a.name, "role_password_admin", f"admin paroli almashtirildi (#{admin_row.id})", ip(request))
                kill_password_sessions(admin_row.id, "Admin paroli o'zgartirildi. Qayta kiring")
                request.session.flush()
                return redirect("/login/?changed=1")
            if shared:
                shared.hash, shared.lookup, shared.blocked, shared.expires_at = make_password(pw), sec.lookup_of(pw), False, None
                shared.save()
                kill_password_sessions(shared.id, "Umumiy parol o'zgartirildi. Yangi parol bilan qayta kiring")
                sec.audit(a.name, "role_password_user", f"umumiy parol almashtirildi (#{shared.id})", ip(request))
            else:
                row = sec.make_password_row("Umumiy parol (barcha foydalanuvchilar)", "user", pw, is_shared=True)
                sec.audit(a.name, "role_password_user", f"umumiy parol yaratildi (#{row.id})", ip(request))
            flash(request, "Umumiy parol saqlandi")
            return redirect("panel_roles")
        bound[role] = form
    return page(request, "chat/panel/roles.html", "roles", shared=shared,
                admin_form=bound.get("admin") or RolePasswordForm(role="admin", target=admin_row),
                user_form=bound.get("user") or RolePasswordForm(role="user", target=shared))


# ---------------- Foydalanuvchilar (CRUD YO'Q) ----------------
@admin_required
def users(request):
    since = timezone.now() - timedelta(hours=SESSION_HOURS)
    rows = (ChatSession.objects.select_related("password").filter(created_at__gt=since)
            .filter(revoked=False) | ChatSession.objects.select_related("password").filter(created_at__gt=since, password__blocked=True))
    items = [{"s": s, "online": s.id in ONLINE, "self": s.id == request.chat.sid}
             for s in rows.order_by("-id").distinct()[:200]]
    return page(request, "chat/panel/users.html", "users", items=items)


@admin_required
def user_action(request, sid, action):
    if action not in ("block", "unblock", "kick", "mute", "unmute"):
        raise Http404  # yaratish/tahrirlash/o'chirish kabi amallar mavjud emas
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    s = get_object_or_404(ChatSession.objects.select_related("password"), pk=sid)
    a = request.chat
    if action == "block":
        if s.password_id == a.pid:
            flash(request, "O'zingiz kirgan parolni bloklab bo'lmaydi", "err")
        else:
            Password.objects.filter(pk=s.password_id).update(blocked=True)
            kill_password_sessions(s.password_id, "Parolingiz bloklandi")
            sec.audit(a.name, "user_block", f"{s.name} (sessiya #{s.id}, parol #{s.password_id})", ip(request))
            flash(request, "Bloklandi")
    elif action == "unblock":
        Password.objects.filter(pk=s.password_id).update(blocked=False)
        sec.audit(a.name, "user_unblock", f"{s.name} (parol #{s.password_id})", ip(request))
        flash(request, "Blok olib tashlandi")
    elif s.id == a.sid:
        flash(request, "O'zingizga bu amalni qo'llab bo'lmaydi", "err")
    elif action == "kick":
        ChatSession.objects.filter(pk=s.id).update(revoked=True)
        kick_sessions([s.id], "Admin sizni chatdan chiqarib yubordi")
        sec.audit(a.name, "user_kick", f"{s.name} (sessiya #{s.id})", ip(request))
        flash(request, "Chiqarib yuborildi")
    elif action == "mute":
        reason = sec.clean_text(request.POST.get("reason", ""), 120) or ""
        ChatSession.objects.filter(pk=s.id).update(muted=True, mute_reason=reason)
        group_send(f"s{s.id}", {"type": "muted", "muted": True, "reason": reason})
        presence_refresh()
        sec.audit(a.name, "user_mute", f"{s.name} (sessiya #{s.id}){': ' + reason if reason else ''}", ip(request))
        flash(request, "Ovozsiz qilindi")
    elif action == "unmute":
        ChatSession.objects.filter(pk=s.id).update(muted=False, mute_reason="")
        group_send(f"s{s.id}", {"type": "muted", "muted": False, "reason": ""})
        presence_refresh()
        sec.audit(a.name, "user_unmute", f"{s.name} (sessiya #{s.id})", ip(request))
        flash(request, "Ovoz yoqildi")
    return redirect("panel_users")


# ---------------- Parollar (to'liq CRUD) ----------------
@admin_required
def passwords(request):
    rows = []
    for p in Password.objects.order_by("-id"):
        names = [o["name"] for sid, o in ONLINE.items() if ChatSession.objects.filter(pk=sid, password_id=p.id).exists()]
        rows.append({"p": p, "online": names, "self": p.id == request.chat.pid})
    return page(request, "chat/panel/passwords.html", "passwords", rows=rows)


@admin_required
@require_http_methods(["GET", "POST"])
def password_form(request, pk=None):
    inst = get_object_or_404(Password, pk=pk) if pk else None
    form = PasswordForm(request.POST or None, instance=inst, me_pid=request.chat.pid)
    if request.method == "POST" and form.is_valid():
        row = form.save()
        if inst and form.revoke:
            kill_password_sessions(row.id, "Parol o'zgartirildi. Qayta kiring")
        sec.audit(request.chat.name, "password_update" if inst else "password_create",
                  f"#{row.id} \"{row.label}\" rol={row.role}", ip(request))
        flash(request, "Saqlandi")
        return redirect("panel_passwords")
    note = "PAROL YOKI ROL O'ZGARSA, SHU PAROL BILAN KIRGAN HAMMA UZILADI" if inst else None
    return form_page(request, "passwords", "Parolni tahrirlash" if inst else "Yangi parol", form, "panel_passwords", note=note,
                     status=400 if request.method == "POST" else 200)


@admin_required
@require_POST
def password_toggle(request, pk):
    p = get_object_or_404(Password, pk=pk)
    if p.id == request.chat.pid:
        flash(request, "O'zingiz kirgan parolni bloklab bo'lmaydi", "err")
    elif not p.blocked and p.role == "admin" and sec.active_admin_count(p.id) == 0:
        flash(request, "Oxirgi admin parolini bloklab bo'lmaydi", "err")
    else:
        p.blocked = not p.blocked
        p.save(update_fields=["blocked"])
        if p.blocked:
            kill_password_sessions(p.id, "Parolingiz bloklandi")
        sec.audit(request.chat.name, "password_update", f"#{p.id} {'bloklandi' if p.blocked else 'ochildi'}", ip(request))
        flash(request, "Bloklandi" if p.blocked else "Ochildi")
    return redirect("panel_passwords")


@admin_required
@require_http_methods(["GET", "POST"])
def password_delete(request, pk):
    p = get_object_or_404(Password, pk=pk)
    err = None
    if p.id == request.chat.pid:
        err = "O'zingiz kirgan parolni o'chirib bo'lmaydi"
    elif p.role == "admin" and sec.active_admin_count(p.id) == 0:
        err = "Oxirgi admin parolini o'chirib bo'lmaydi"
    if err:
        flash(request, err, "err")
        return redirect("panel_passwords")
    if request.method == "POST":
        kill_password_sessions(p.id, "Parolingiz o'chirildi")
        sec.audit(request.chat.name, "password_delete", f"#{p.id} \"{p.label}\"", ip(request))
        p.delete()
        flash(request, "O'chirildi")
        return redirect("panel_passwords")
    return confirm_page(request, "passwords", f"\"{p.label}\" paroli o'chirilsinmi? Shu parol bilan kirganlar uziladi.", "panel_passwords")


# ---------------- Xabarlar (to'liq CRUD) ----------------
@admin_required
def messages_list(request):
    try:
        before = int(request.GET.get("before", "")) or None
    except ValueError:
        before = None
    qs = Message.objects.select_related("file", "sticker")
    if before:
        qs = qs.filter(pk__lt=before)
    rows = list(qs.order_by("-id")[:51])
    return page(request, "chat/panel/messages.html", "messages", rows=rows[:50], more=rows[49].id if len(rows) > 50 else None)


@admin_required
@require_http_methods(["GET", "POST"])
def message_form(request, pk=None):
    inst = get_object_or_404(Message, pk=pk, deleted=False) if pk else None
    form = AdminMessageForm(request.POST or None, initial={"text": inst.text} if inst else None)
    if request.method == "POST" and form.is_valid():
        text = form.cleaned_data["text"]
        if inst:
            Message.objects.filter(pk=inst.pk).update(text=text, edited_at=timezone.now())
            push_update(inst.pk)
            sec.audit(request.chat.name, "message_update", f"#{inst.pk}", ip(request))
        else:
            m = create_message(request.chat, "text", text)
            sec.audit(request.chat.name, "message_create", f"#{m.id}", ip(request))
        flash(request, "Saqlandi")
        return redirect("panel_messages")
    return form_page(request, "messages", "Xabarni tahrirlash" if inst else "Yangi xabar (admin nomidan)", form, "panel_messages",
                     status=400 if request.method == "POST" else 200)


@admin_required
@require_http_methods(["GET", "POST"])
def message_delete(request, pk):
    m = get_object_or_404(Message, pk=pk, deleted=False)
    if request.method == "POST":
        remove_message(m.pk)
        sec.audit(request.chat.name, "message_delete", f"#{pk}", ip(request))
        flash(request, "O'chirildi")
        return redirect("panel_messages")
    return confirm_page(request, "messages", "Xabar (va biriktirilgan fayl) o'chirilsinmi?", "panel_messages")


# ---------------- Stikerlar (to'liq CRUD) ----------------
def _sticker_store(f):
    return store_upload(f, settings.STICKER_DIR, sec.STICKER_EXTS, 1024 * 1024)


@admin_required
def stickers(request):
    return page(request, "chat/panel/stickers.html", "stickers", items=Sticker.objects.order_by("-id"))


@admin_required
@require_http_methods(["GET", "POST"])
def sticker_form(request):
    form = StickerCreateForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            info = _sticker_store(form.cleaned_data["image"])
        except UploadError as e:
            form.add_error("image", str(e))
        else:
            st = Sticker.objects.create(name=form.cleaned_data["name"], stored_name=info["stored"])
            sec.audit(request.chat.name, "sticker_create", f"#{st.id} \"{st.name}\"", ip(request))
            flash(request, "Yuklandi")
            return redirect("panel_stickers")
    return form_page(request, "stickers", "Yangi stiker", form, "panel_stickers", "Yuklash", True,
                     status=400 if request.method == "POST" else 200)


@admin_required
@require_http_methods(["GET", "POST"])
def sticker_rename(request, pk):
    st = get_object_or_404(Sticker, pk=pk)
    form = NameForm(request.POST or None, initial={"name": st.name})
    if request.method == "POST" and form.is_valid():
        st.name = form.cleaned_data["name"]
        st.save(update_fields=["name"])
        sec.audit(request.chat.name, "sticker_update", f"#{pk} \"{st.name}\"", ip(request))
        return redirect("panel_stickers")
    return form_page(request, "stickers", "Stiker nomini o'zgartirish", form, "panel_stickers",
                     status=400 if request.method == "POST" else 200)


@admin_required
@require_http_methods(["GET", "POST"])
def sticker_image(request, pk):
    st = get_object_or_404(Sticker, pk=pk)
    form = ImageForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            info = _sticker_store(form.cleaned_data["image"])
        except UploadError as e:
            form.add_error("image", str(e))
        else:
            try:
                os.unlink(settings.STICKER_DIR / st.stored_name)
            except FileNotFoundError:
                pass
            st.stored_name = info["stored"]
            st.save(update_fields=["stored_name"])
            sec.audit(request.chat.name, "sticker_image_replace", f"#{pk}", ip(request))
            return redirect("panel_stickers")
    return form_page(request, "stickers", "Stiker rasmini almashtirish", form, "panel_stickers", "Almashtirish", True,
                     status=400 if request.method == "POST" else 200)


@admin_required
@require_http_methods(["GET", "POST"])
def sticker_delete(request, pk):
    st = get_object_or_404(Sticker, pk=pk)
    if request.method == "POST":
        try:
            os.unlink(settings.STICKER_DIR / st.stored_name)
        except FileNotFoundError:
            pass
        st.delete()
        sec.audit(request.chat.name, "sticker_delete", f"#{pk} \"{st.name}\"", ip(request))
        flash(request, "O'chirildi")
        return redirect("panel_stickers")
    return confirm_page(request, "stickers", f"\"{st.name}\" stikeri o'chirilsinmi?", "panel_stickers")


# ---------------- Yuklangan fayllar (to'liq CRUD) ----------------
@admin_required
def files(request):
    rows = [{"f": f, "message_id": (Message.objects.filter(file=f).values_list("id", flat=True).first())}
            for f in StoredFile.objects.order_by("-id")[:300]]
    return page(request, "chat/panel/files.html", "files", rows=rows)


@admin_required
@require_http_methods(["GET", "POST"])
def file_new(request):
    form = FileForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            info = store_upload(form.cleaned_data["file"], settings.UPLOAD_DIR, sec.allowed_exts(), sec.max_file_bytes())
        except UploadError as e:
            form.add_error("file", str(e))
        else:
            row = save_file_row(info, request.chat)
            sec.audit(request.chat.name, "file_create", f"#{row.id} \"{row.original_name}\"", ip(request))
            flash(request, "Yuklandi")
            return redirect("panel_files")
    return form_page(request, "files", "Yangi fayl yuklash", form, "panel_files", "Yuklash", True,
                     status=400 if request.method == "POST" else 200)


@admin_required
@require_http_methods(["GET", "POST"])
def file_rename(request, pk):
    f = get_object_or_404(StoredFile, pk=pk)
    form = NameForm(request.POST or None, initial={"name": f.original_name})
    if request.method == "POST" and form.is_valid():
        name = sec.sanitize_filename(form.cleaned_data["name"])
        if sec.ext_of(name) != sec.ext_of(f.original_name):
            form.add_error("name", "Fayl kengaytmasini o'zgartirib bo'lmaydi")
        else:
            f.original_name = name
            f.save(update_fields=["original_name"])
            sec.audit(request.chat.name, "file_update", f"#{pk} \"{name}\"", ip(request))
            return redirect("panel_files")
    return form_page(request, "files", "Fayl nomini tahrirlash", form, "panel_files", note="KENGAYTMA O'ZGARMAYDI",
                     status=400 if request.method == "POST" else 200)


@admin_required
@require_http_methods(["GET", "POST"])
def file_replace(request, pk):
    f = get_object_or_404(StoredFile, pk=pk)
    form = FileForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            info = store_upload(form.cleaned_data["file"], settings.UPLOAD_DIR, sec.allowed_exts(), sec.max_file_bytes())
        except UploadError as e:
            form.add_error("file", str(e))
        else:
            try:
                os.unlink(settings.UPLOAD_DIR / f.stored_name)
            except FileNotFoundError:
                pass
            f.stored_name, f.original_name, f.mime, f.size = info["stored"], info["original"], info["mime"], info["size"]
            f.save()
            m = Message.objects.filter(file=f).first()
            if m:
                push_update(m.pk)
            sec.audit(request.chat.name, "file_replace", f"#{pk} \"{f.original_name}\"", ip(request))
            return redirect("panel_files")
    return form_page(request, "files", "Faylni almashtirish", form, "panel_files", "Almashtirish", True,
                     status=400 if request.method == "POST" else 200)


@admin_required
@require_http_methods(["GET", "POST"])
def file_delete(request, pk):
    f = get_object_or_404(StoredFile, pk=pk)
    if request.method == "POST":
        m = Message.objects.filter(file=f).first()
        delete_stored_file(f)
        if m:
            push_update(m.pk)
        sec.audit(request.chat.name, "file_delete", f"#{pk}", ip(request))
        flash(request, "O'chirildi")
        return redirect("panel_files")
    return confirm_page(request, "files", f"\"{f.original_name}\" fayli o'chirilsinmi?", "panel_files")


# ---------------- Sozlamalar (ko'rish va o'zgartirish) ----------------
@admin_required
@require_http_methods(["GET", "POST"])
def settings_view(request):
    initial = {k: sec.get_setting(k) for k in sec.SETTING_DEFS}
    form = SettingsForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        for k, v in form.cleaned_data.items():
            sec.set_setting(k, str(v))
        sec.audit(request.chat.name, "setting_update", ", ".join(f"{k}={v}" for k, v in form.cleaned_data.items()), ip(request))
        flash(request, "Saqlandi")
        return redirect("panel_settings")
    return form_page(request, "settings", "Sozlamalar", form, "panel_dashboard",
                     status=400 if request.method == "POST" else 200)


# ---------------- Audit jurnali: FAQAT O'QILADI ----------------
@admin_required
@require_safe
def audit_view(request):
    try:
        before = int(request.GET.get("before", "")) or None
    except ValueError:
        before = None
    qs = AuditEntry.objects.all()
    if before:
        qs = qs.filter(pk__lt=before)
    rows = list(qs[:101])
    return page(request, "chat/panel/audit.html", "audit", rows=rows[:100], more=rows[99].id if len(rows) > 100 else None)
