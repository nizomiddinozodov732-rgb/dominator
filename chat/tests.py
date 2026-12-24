"""Django testlari: kirish qoidalari, admin CRUD, fayllar, xavfsizlik, WebSocket va qo'ng'iroq signalizatsiyasi."""
import json
import tempfile
from pathlib import Path

from asgiref.sync import sync_to_async
from channels.routing import URLRouter
from channels.sessions import SessionMiddlewareStack
from channels.testing import WebsocketCommunicator
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, TransactionTestCase, override_settings

from . import consumers
from . import security as sec
from . import views
from .models import AuditEntry, ChatSession, Message, Password, Sticker, StoredFile
from .routing import websocket_urlpatterns

ORIGIN = "http://testserver"
ADMIN_PW, USER_PW = "Admin-Parol-12345", "azizparol1"
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c63f8cfc000000301010018dd8db00000000049454e44ae426082")
TMP = tempfile.mkdtemp()


def fresh_client(**kw):
    return Client(HTTP_ORIGIN=ORIGIN, **kw)


def login(pw, name="", client=None):
    c = client or fresh_client()
    r = c.post("/login/", {"password": pw, "name": name})
    return c, r


@override_settings(UPLOAD_DIR=Path(TMP) / "u", STICKER_DIR=Path(TMP) / "u" / "s")
class BaseCase(TestCase):
    def setUp(self):
        cache.clear()
        Path(TMP, "u", "s").mkdir(parents=True, exist_ok=True)
        Password.objects.all().delete()  # post_migrate yaratgan boshlang'ich admin qatorini olib tashlaymiz
        sec.make_password_row("Admin", "admin", ADMIN_PW)
        sec.make_password_row("Aziz", "user", USER_PW)
        self.admin, _ = login(ADMIN_PW)
        self.user, _ = login(USER_PW, "Aziz")

    def post(self, c, url, data=None, **kw):
        return c.post(url, data or {}, **kw)


class LoginTests(BaseCase):
    def test_admin_without_name(self):
        c, r = login(ADMIN_PW)
        self.assertEqual((r.status_code, r["Location"]), (302, "/panel/"))
        self.assertEqual(ChatSession.objects.latest("id").name, "Admin")

    def test_admin_with_name(self):
        c, r = login(ADMIN_PW, "Bosh admin")
        self.assertEqual(ChatSession.objects.latest("id").name, "Bosh admin")

    def test_user_requires_name_and_creates_no_session(self):
        n = ChatSession.objects.count()
        c, r = login(USER_PW, "")
        self.assertEqual(r.status_code, 400)
        self.assertContains(r, "Ismingizni kiriting", status_code=400)
        self.assertEqual(ChatSession.objects.count(), n)
        self.assertNotIn("sid", r.cookies if r.cookies.get("sid") and r.cookies["sid"].value else {})

    def test_user_with_name_goes_to_chat(self):
        c, r = login(USER_PW, "Vali")
        self.assertEqual((r.status_code, r["Location"]), (302, "/"))

    def test_bad_name_rejected(self):
        self.assertEqual(login(USER_PW, "<b>x</b>")[1].status_code, 400)

    def test_wrong_blocked_expired_give_generic_message(self):
        for pw in ("xato-parol-bor",):
            r = login(pw, "Ali")[1]
            self.assertContains(r, "Parol noto&#x27;g&#x27;ri yoki muddati tugagan", status_code=401)
        Password.objects.filter(lookup=sec.lookup_of(USER_PW)).update(blocked=True)
        self.assertEqual(login(USER_PW, "Ali")[1].status_code, 401)
        Password.objects.filter(lookup=sec.lookup_of(USER_PW)).update(blocked=False, expires_at="2020-01-01T00:00:00Z")
        self.assertEqual(login(USER_PW, "Ali")[1].status_code, 401)

    def test_rate_limit(self):
        cache.clear()
        old = views.LOGIN_RATE_MAX
        views.LOGIN_RATE_MAX = 5
        try:
            codes = [login("xato-parol-bor", "Ali")[1].status_code for _ in range(7)]
        finally:
            views.LOGIN_RATE_MAX = old
        self.assertEqual(codes, [401] * 5 + [429] * 2)

    def test_origin_required_and_csrf_enforced(self):
        self.assertEqual(Client().post("/login/", {"password": USER_PW, "name": "Ali"}).status_code, 403)
        self.assertEqual(Client(HTTP_ORIGIN="http://evil.com").post("/login/", {"password": USER_PW, "name": "Ali"}).status_code, 403)
        self.assertEqual(Client(HTTP_ORIGIN=ORIGIN, enforce_csrf_checks=True).post("/login/", {"password": USER_PW, "name": "Ali"}).status_code, 403)

    def test_session_cookie_flags(self):
        _, r = login(USER_PW, "Ali")
        c = r.cookies["sid"]
        self.assertTrue(c["httponly"])
        self.assertEqual(c["samesite"], "Strict")

    def test_security_headers(self):
        r = fresh_client().get("/login/")
        csp = r["Content-Security-Policy"]
        for part in ("script-src 'self'", "style-src 'self'", "font-src 'self'", "object-src 'none'", "frame-ancestors 'none'"):
            self.assertIn(part, csp)
        self.assertIn("camera=(self)", r["Permissions-Policy"])
        self.assertEqual(r["X-Content-Type-Options"], "nosniff")
        self.assertNotIn("<script>", r.content.decode().replace("<script src", ""))
        self.assertNotIn(" style=", r.content.decode())


class AccessTests(BaseCase):
    def test_user_cannot_reach_panel(self):
        for url in ("/panel/", "/panel/passwords/", "/panel/users/", "/panel/audit/", "/panel/roles/", "/panel/settings/"):
            self.assertEqual(self.user.get(url).status_code, 403, url)
        self.assertEqual(self.post(self.user, "/panel/roles/", {"role": "user", "password": "hacker-parol-1"}).status_code, 403)

    def test_anonymous_redirected(self):
        r = fresh_client().get("/panel/")
        self.assertEqual((r.status_code, r["Location"]), (302, "/login/"))
        self.assertEqual(fresh_client().get("/").status_code, 302)
        self.assertEqual(fresh_client().get("/uploads/" + "a" * 32 + ".png").status_code, 302)

    def test_users_section_has_only_block_kick_mute(self):
        sid = self.user.session["sid"]
        for action in ("delete", "edit", "create", "update", "remove"):
            self.assertEqual(self.post(self.admin, f"/panel/users/{sid}/{action}/").status_code, 404, action)
        for url in ("/panel/users/new/", f"/panel/users/{sid}/edit/", f"/panel/users/{sid}/delete/"):
            self.assertEqual(self.admin.get(url).status_code, 404, url)

    def test_self_protection(self):
        me = self.admin.session["sid"]
        for a in ("kick", "mute"):
            self.post(self.admin, f"/panel/users/{me}/{a}/")
        self.post(self.admin, f"/panel/users/{me}/block/")
        self.assertFalse(Password.objects.get(lookup=sec.lookup_of(ADMIN_PW)).blocked)
        self.assertFalse(ChatSession.objects.get(pk=me).revoked)
        self.assertFalse(ChatSession.objects.get(pk=me).muted)


class AdminCrudTests(BaseCase):
    def test_password_crud_and_rules(self):
        c = self.admin
        r = self.post(c, "/panel/passwords/new/", {"label": "Bobur", "role": "user", "password": "boburparol1"})
        self.assertEqual(r.status_code, 302)
        bobur = Password.objects.get(label="Bobur")
        self.assertEqual(self.post(c, "/panel/passwords/new/", {"label": "Dup", "role": "user", "password": USER_PW}).status_code, 400)
        self.assertContains(self.post(c, "/panel/passwords/new/", {"label": "Dup", "role": "user", "password": USER_PW}), "Bu parol band", status_code=400)
        self.assertEqual(self.post(c, "/panel/passwords/new/", {"label": "Q", "role": "user", "password": "qisqa"}).status_code, 400)
        self.assertEqual(self.post(c, "/panel/passwords/new/", {"label": "A2", "role": "admin", "password": "short-admin"}).status_code, 400)
        self.assertEqual(self.post(c, "/panel/passwords/new/", {"label": "A2", "role": "admin", "password": "ikkinchi-admin-99"}).status_code, 302)
        # tahrirlash: parol almashsa sessiyalar uziladi
        bc, _ = login("boburparol1", "Bobur")
        self.assertEqual(bc.get("/").status_code, 200)
        r = self.post(c, f"/panel/passwords/{bobur.id}/edit/", {"label": "Bobur 2", "role": "user", "password": "yangi-parol-77"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(bc.get("/").status_code, 302)
        self.assertEqual(login("boburparol1", "Bobur")[1].status_code, 401)
        self.assertEqual(login("yangi-parol-77", "Bobur")[1].status_code, 302)
        # bloklash/ochish
        self.post(c, f"/panel/passwords/{bobur.id}/toggle/")
        self.assertTrue(Password.objects.get(pk=bobur.id).blocked)
        # o'chirish (tasdiqlash sahifasi, keyin POST)
        self.assertEqual(c.get(f"/panel/passwords/{bobur.id}/delete/").status_code, 200)
        self.post(c, f"/panel/passwords/{bobur.id}/delete/")
        self.assertFalse(Password.objects.filter(pk=bobur.id).exists())

    def test_self_and_last_admin_protection(self):
        c = self.admin
        me = Password.objects.get(lookup=sec.lookup_of(ADMIN_PW))
        self.post(c, f"/panel/passwords/{me.id}/toggle/")
        self.assertFalse(Password.objects.get(pk=me.id).blocked)
        self.post(c, f"/panel/passwords/{me.id}/delete/")
        self.assertTrue(Password.objects.filter(pk=me.id).exists())
        r = self.post(c, f"/panel/passwords/{me.id}/edit/", {"label": "x", "role": "user"})
        self.assertEqual(r.status_code, 400)
        # ikkinchi admin yaratib, birinchisini undan o'chirish -> oxirgi admin himoyasi
        self.post(c, "/panel/passwords/new/", {"label": "A2", "role": "admin", "password": "ikkinchi-admin-99"})
        a2 = Password.objects.get(label="A2")
        c2, _ = login("ikkinchi-admin-99")
        self.post(c2, f"/panel/passwords/{me.id}/delete/")  # birinchi admin o'chdi
        self.assertFalse(Password.objects.filter(pk=me.id).exists())
        self.assertEqual(c.get("/panel/").status_code, 302)  # uning sessiyasi darhol bekor
        self.post(c2, f"/panel/passwords/{a2.id}/toggle/")
        self.post(c2, f"/panel/passwords/{a2.id}/delete/")
        self.assertTrue(Password.objects.filter(pk=a2.id, blocked=False).exists())

    def test_shared_user_password_and_admin_password(self):
        c = self.admin
        self.assertEqual(self.post(c, "/panel/roles/", {"role": "user", "password": "hamma-uchun-1"}).status_code, 302)
        u1, r1 = login("hamma-uchun-1", "Ali")
        u2, r2 = login("hamma-uchun-1", "Vali")
        self.assertEqual((r1.status_code, r2.status_code), (302, 302))
        self.assertNotEqual(u1.session["sid"], u2.session["sid"])
        self.assertEqual(login("hamma-uchun-1", "")[1].status_code, 400)
        self.assertEqual(self.post(c, "/panel/roles/", {"role": "user", "password": ADMIN_PW}).status_code, 200)  # to'qnashuv
        self.assertEqual(Password.objects.filter(is_shared=True).count(), 1)
        self.post(c, "/panel/roles/", {"role": "user", "password": "yangi-umumiy-2"})
        self.assertEqual(Password.objects.filter(is_shared=True).count(), 1)
        self.assertEqual(u1.get("/").status_code, 302)  # eski sessiya uzildi
        self.assertEqual(login("hamma-uchun-1", "Ali")[1].status_code, 401)
        self.assertEqual(login("yangi-umumiy-2", "Ali")[1].status_code, 302)
        r = self.post(c, "/panel/roles/", {"role": "admin", "password": "Yangi-Admin-Parol-1"})
        self.assertEqual(r["Location"], "/login/?changed=1")
        self.assertEqual(login(ADMIN_PW)[1].status_code, 401)
        a, ra = login("Yangi-Admin-Parol-1")
        self.assertEqual(ChatSession.objects.get(pk=a.session["sid"]).name, "Admin")

    def test_messages_crud(self):
        c = self.admin
        self.assertEqual(self.post(c, "/panel/messages/new/", {"text": "Admin xabari"}).status_code, 302)
        m = Message.objects.get(text="Admin xabari")
        self.assertEqual(self.post(c, f"/panel/messages/{m.id}/edit/", {"text": "Tahrir"}).status_code, 302)
        m.refresh_from_db(); self.assertEqual((m.text, bool(m.edited_at)), ("Tahrir", True))
        self.assertContains(c.get("/panel/messages/"), "Tahrir")
        self.post(c, f"/panel/messages/{m.id}/delete/")
        m.refresh_from_db(); self.assertTrue(m.deleted)
        self.assertEqual(c.get(f"/panel/messages/{m.id}/edit/").status_code, 404)

    def test_sticker_crud(self):
        c = self.admin
        up = lambda data, name="s.png": SimpleUploadedFile(name, data)
        self.assertEqual(self.post(c, "/panel/stickers/new/", {"name": "Kulgi", "image": up(PNG)}).status_code, 302)
        st = Sticker.objects.get(name="Kulgi")
        self.assertEqual(self.post(c, f"/panel/stickers/{st.id}/rename/", {"name": "Yangi"}).status_code, 302)
        old = st.stored_name
        self.assertEqual(self.post(c, f"/panel/stickers/{st.id}/image/", {"image": up(PNG, "b.png")}).status_code, 302)
        st.refresh_from_db(); self.assertNotEqual(st.stored_name, old)
        self.assertEqual(self.post(c, "/panel/stickers/new/", {"name": "Katta", "image": up(PNG + b"0" * 1_100_000)}).status_code, 400)
        self.assertEqual(self.post(c, "/panel/stickers/new/", {"name": "Mp3", "image": up(b"ID3....", "a.mp3")}).status_code, 400)
        self.assertEqual(self.post(self.user, "/panel/stickers/new/", {"name": "x", "image": up(PNG)}).status_code, 403)
        self.assertEqual(self.user.get("/").status_code, 200)
        self.post(c, f"/panel/stickers/{st.id}/delete/")
        self.assertFalse(Sticker.objects.exists())

    def test_files_crud_and_settings(self):
        c = self.admin
        self.assertEqual(self.post(c, "/panel/files/new/", {"file": SimpleUploadedFile("hujjat.txt", b"hujjat")}).status_code, 302)
        f = StoredFile.objects.get(original_name="hujjat.txt")
        self.assertEqual((f.size, f.mime, f.uploader_name), (6, "text/plain", "Admin"))
        self.assertEqual(self.post(c, f"/panel/files/{f.id}/rename/", {"name": "yangi.txt"}).status_code, 302)
        self.assertEqual(self.post(c, f"/panel/files/{f.id}/rename/", {"name": "yangi.html"}).status_code, 400)  # forma xatosi
        f.refresh_from_db(); self.assertEqual(f.original_name, "yangi.txt")
        self.post(c, f"/panel/files/{f.id}/replace/", {"file": SimpleUploadedFile("h2.txt", b"yangi matn")})
        f.refresh_from_db(); self.assertEqual(f.size, 10)
        self.post(c, f"/panel/files/{f.id}/delete/")
        self.assertFalse(StoredFile.objects.exists())
        # sozlamalar
        s = {"max_file_mb": 50, "allowed_exts": "png,pdf", "max_message_len": 4000}
        self.assertEqual(self.post(c, "/panel/settings/", s).status_code, 302)
        r = self.post(self.user, "/send/", {"file": SimpleUploadedFile("a.docx", b"PK\x03\x04")}, HTTP_ACCEPT="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.post(c, "/panel/settings/", {**s, "max_file_mb": 51}).status_code, 400)
        self.assertEqual(self.post(c, "/panel/settings/", {**s, "allowed_exts": "png,ex/e"}).status_code, 400)
        self.post(c, "/panel/settings/", {**s, "allowed_exts": "*", "max_file_mb": 1})
        r = self.post(self.user, "/send/", {"file": SimpleUploadedFile("big.zip", b"PK\x03\x04" + b"0" * 1_200_000)}, HTTP_ACCEPT="application/json")
        self.assertEqual(r.status_code, 400)

    def test_audit_is_read_only_and_has_no_passwords(self):
        r = self.admin.get("/panel/audit/")
        self.assertContains(r, "login_ok")
        self.assertNotContains(r, ADMIN_PW)
        self.assertNotContains(r, USER_PW)
        for m in ("post", "put", "delete"):
            self.assertIn(getattr(self.admin, m)("/panel/audit/", HTTP_ORIGIN=ORIGIN).status_code, (405, 404))
        self.assertTrue(AuditEntry.objects.filter(action="login_fail").count() == 0)
        login("xato-parol-bor", "x")
        self.assertTrue(AuditEntry.objects.filter(action="login_fail").exists())


class ChatTests(BaseCase):
    def send(self, c, data, **kw):
        return c.post("/send/", data, HTTP_ACCEPT="application/json", **kw)

    def test_send_history_delete(self):
        for i in range(60):
            self.assertEqual(self.send(self.user, {"text": f"xabar {i}"}).json()["ok"], True)
        r = self.user.get("/history/?before=" + str(Message.objects.order_by("-id")[49].id)).json()
        self.assertTrue(r["ok"])
        page = self.user.get("/")
        self.assertContains(page, "Oldingi xabarlar")
        self.assertContains(page, "xabar 59")
        self.assertNotContains(page, "xabar 0<")
        m = Message.objects.latest("id")
        self.assertEqual(self.post(self.admin, f"/message/{m.id}/delete/", HTTP_ACCEPT="application/json").status_code, 403)
        self.assertEqual(self.post(self.user, f"/message/{m.id}/delete/", HTTP_ACCEPT="application/json").json()["ok"], True)
        m.refresh_from_db(); self.assertTrue(m.deleted)
        self.assertContains(self.user.get("/"), "Bu xabar o'chirilgan")

    def test_empty_long_and_xss(self):
        self.assertEqual(self.send(self.user, {"text": "   "}).status_code, 400)
        self.assertEqual(self.send(self.user, {"text": "x" * 5000}).status_code, 400)
        self.send(self.user, {"text": "<img src=x onerror=alert(1)>"})
        page = self.user.get("/").content.decode()
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", page)
        self.assertNotIn("<img src=x", page)

    def test_no_js_form_post_redirects_and_shows_error(self):
        r = self.user.post("/send/", {"text": "  "})
        self.assertEqual(r.status_code, 302)
        self.assertContains(self.user.get("/"), "Xabar 1–4000")

    def test_mute(self):
        sid = self.user.session["sid"]
        self.post(self.admin, f"/panel/users/{sid}/mute/", {"reason": "Spam"})
        r = self.send(self.user, {"text": "yozaman"})
        self.assertEqual(r.status_code, 403)
        self.assertIn("Spam", r.json()["error"])
        self.assertEqual(self.send(self.user, {"file": SimpleUploadedFile("a.png", PNG)}).status_code, 403)
        self.assertContains(self.user.get("/"), "Siz ovozsiz qilingansiz: Spam")
        self.post(self.admin, f"/panel/users/{sid}/unmute/")
        self.assertTrue(self.send(self.user, {"text": "yana yozaman"}).json()["ok"])

    def test_files_any_type_and_safe_serving(self):
        cases = {"hisobot.docx": b"PK\x03\x04docx", "jadval.xlsx": b"PK\x03\x04x", "taqdimot.pptx": b"PK\x03\x04p", "dastur.exe": b"MZ\x90",
                 "sahifa.html": b"<script>alert(1)</script>", "skript.js": b"alert(1)", "rasm.svg": b"<svg onload=alert(1)>",
                 "arxiv.7z": b"7z\xbc\xaf", "kengaytmasiz": b"abc", "a.psd": b"8BPS"}
        for name, data in cases.items():
            r = self.send(self.user, {"file": SimpleUploadedFile(name, data)})
            self.assertEqual(r.status_code, 200, name)
            f = StoredFile.objects.get(original_name=name)
            g = self.admin.get(f"/uploads/{f.stored_name}")
            self.assertEqual(g.status_code, 200, name)
            self.assertIn("attachment", g["Content-Disposition"], name)
            self.assertEqual(g["X-Content-Type-Options"], "nosniff")
            self.assertEqual(g["Content-Security-Policy"], "sandbox")
            self.assertNotIn("html", g["Content-Type"])
            unknown = name.endswith((".exe", ".html", ".js", ".svg", ".psd")) or "." not in name
            self.assertEqual(f.stored_name.endswith(".bin"), unknown, (name, f.stored_name))

    def test_fake_known_types_rejected_and_no_tmp(self):
        for name, data in (("x.png", b"<html><script>alert(1)</script></html>"), ("ok.png", b"MZ\x90\x00\x03"), ("a.pdf", b"nope"), ("bin.txt", b"a\0b")):
            self.assertEqual(self.send(self.user, {"file": SimpleUploadedFile(name, data)}).status_code, 400, name)

    def test_image_inline_range_and_voice(self):
        self.send(self.user, {"file": SimpleUploadedFile("rasm.png", PNG)})
        f = StoredFile.objects.get(original_name="rasm.png")
        g = self.user.get(f"/uploads/{f.stored_name}")
        self.assertNotIn("attachment", g.get("Content-Disposition", ""))
        self.assertEqual(g["Content-Type"], "image/png")
        part = self.user.get(f"/uploads/{f.stored_name}", HTTP_RANGE="bytes=0-9")
        self.assertEqual((part.status_code, part["Content-Range"].split("/")[0]), (206, "bytes 0-9"))
        self.assertEqual(len(b"".join(part.streaming_content)), 10)
        webm = b"\x1a\x45\xdf\xa3" + b"\0" * 60
        r = self.user.post("/send/?kind=voice", {"file": SimpleUploadedFile("voice.webm", webm)}, HTTP_ACCEPT="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Message.objects.latest("id").kind, "voice")
        self.assertEqual(self.user.post("/send/?kind=voice", {"file": SimpleUploadedFile("voice.png", PNG)}, HTTP_ACCEPT="application/json").status_code, 400)
        self.assertEqual(self.user.get("/uploads/../../etc/passwd").status_code, 404)

    def test_theme_cookie_and_open_redirect(self):
        r = self.post(self.user, "/theme/", {"theme": "light", "next": "/panel/"})
        self.assertEqual((r.status_code, r["Location"], r.cookies["theme"].value), (302, "/panel/", "light"))
        self.assertContains(self.user.get("/"), 'data-theme="light"')
        self.assertEqual(self.post(self.user, "/theme/", {"theme": "dark", "next": "http://evil.com"})["Location"], "/")
        self.assertEqual(self.post(self.user, "/theme/", {"theme": "dark", "next": "//evil.com"})["Location"], "/")
        self.assertNotContains(fresh_client().get("/login/"), "data-theme")

    def test_ice_endpoint(self):
        import os
        os.environ["TURN_URL"], os.environ["TURN_SECRET"] = "turn:t.example.com:3478,turns:t.example.com:443?transport=tcp", "geheim"
        try:
            d = self.user.get("/api/ice/").json()
        finally:
            del os.environ["TURN_URL"], os.environ["TURN_SECRET"]
        turn = [s for s in d["iceServers"] if "username" in s][0]
        self.assertEqual(len(turn["urls"]), 2)
        self.assertRegex(turn["username"], r"^\d+:\d+$")
        self.assertEqual(fresh_client().get("/api/ice/", HTTP_ACCEPT="application/json").status_code, 401)


# ---------------- WebSocket ----------------
@override_settings(UPLOAD_DIR=Path(TMP) / "u", STICKER_DIR=Path(TMP) / "u" / "s")
class WebSocketTests(TransactionTestCase):
    def setUp(self):
        cache.clear(); consumers.ONLINE.clear(); consumers.CALLS.clear()
        Path(TMP, "u", "s").mkdir(parents=True, exist_ok=True)
        Password.objects.all().delete()
        sec.make_password_row("Admin", "admin", ADMIN_PW)
        sec.make_password_row("Umumiy", "user", USER_PW)
        self.app = SessionMiddlewareStack(URLRouter(websocket_urlpatterns))

    async def conn(self, pw, name="", origin=ORIGIN, with_cookie=True):
        c, _ = await sync_to_async(login)(pw, name)
        headers = [(b"origin", origin.encode()), (b"host", b"testserver")]
        if with_cookie:
            headers.append((b"cookie", f"sid={c.cookies['sid'].value}".encode()))
        comm = WebsocketCommunicator(self.app, "/ws/chat/", headers=headers)
        ok, _ = await comm.connect()
        return c, comm, ok

    async def drain(self, comm, wanted, tries=10):
        for _ in range(tries):
            if await comm.receive_nothing(timeout=0.3):
                return None
            d = await comm.receive_json_from(timeout=1)
            if d.get("type") == wanted:
                return d
        return None

    async def test_connect_rules(self):
        _, comm, ok = await self.conn(USER_PW, "Ali", with_cookie=False)
        self.assertFalse(ok)
        _, comm, ok = await self.conn(USER_PW, "Ali", origin="http://evil.com")
        self.assertFalse(ok)
        c, comm, ok = await self.conn(USER_PW, "Ali")
        self.assertTrue(ok)
        pres = await self.drain(comm, "presence")
        self.assertEqual([u["name"] for u in pres["list"]], ["Ali"])
        await comm.disconnect()

    async def test_realtime_message_typing_and_bad_events(self):
        c1, w1, _ = await self.conn(USER_PW, "Ali")
        c2, w2, _ = await self.conn(USER_PW, "Vali")
        r = await sync_to_async(c1.post)("/send/", {"text": "Salom"}, HTTP_ACCEPT="application/json")
        self.assertEqual(r.status_code, 200)
        d = await self.drain(w2, "message.new")
        self.assertIn("Salom", d["html"])
        await w1.send_json_to({"type": "typing"})
        self.assertEqual((await self.drain(w2, "typing"))["name"], "Ali")
        await w1.send_json_to({"type": "hack", "x": 1})  # noma'lum hodisa jim o'tkaziladi
        await w1.send_to(text_data="not json")
        await w1.send_json_to({"type": "typing"})
        self.assertIsNotNone(await self.drain(w2, "typing"))
        await w1.disconnect(); await w2.disconnect()

    async def test_block_and_password_change_disconnect_immediately(self):
        admin, wa, _ = await self.conn(ADMIN_PW)
        user, wu, _ = await self.conn(USER_PW, "Ali")
        sid = await sync_to_async(lambda: user.session["sid"])()
        await sync_to_async(admin.post)(f"/panel/users/{sid}/block/", {})
        d = await self.drain(wu, "kicked")
        self.assertIsNotNone(d)
        self.assertEqual((await wu.receive_output(timeout=1))["type"], "websocket.close")
        self.assertEqual((await sync_to_async(user.get)("/")).status_code, 302)
        self.assertEqual((await sync_to_async(login)(USER_PW, "Ali"))[1].status_code, 401)
        await wa.disconnect()

    async def test_kick_and_mute_events(self):
        admin, wa, _ = await self.conn(ADMIN_PW)
        user, wu, _ = await self.conn(USER_PW, "Ali")
        sid = await sync_to_async(lambda: user.session["sid"])()
        await sync_to_async(admin.post)(f"/panel/users/{sid}/mute/", {"reason": "Spam"})
        d = await self.drain(wu, "muted")
        self.assertEqual((d["muted"], d["reason"]), (True, "Spam"))
        await sync_to_async(admin.post)(f"/panel/users/{sid}/kick/", {})
        self.assertIsNotNone(await self.drain(wu, "kicked"))
        await wa.disconnect()

    async def test_call_signaling_is_guarded(self):
        _, w1, _ = await self.conn(USER_PW, "Caller")
        _, w2, _ = await self.conn(USER_PW, "Callee")
        _, w3, _ = await self.conn(USER_PW, "Third")
        sids = {u["name"]: u["sid"] for u in (await self.drain(w3, "presence", 20))["list"]}
        while len(sids) < 3:
            sids = {u["name"]: u["sid"] for u in (await self.drain(w3, "presence", 20))["list"]}
        a, b, t = sids["Caller"], sids["Callee"], sids["Third"]
        await w1.send_json_to({"type": "call:invite", "to": b, "video": True})
        inc = await self.drain(w2, "call:incoming")
        self.assertEqual((inc["from"], inc["video"]), (a, True))
        # qabul qilinmaguncha signal o'tmaydi
        await w1.send_json_to({"type": "call:signal", "to": b, "data": {"candidate": {"candidate": "x"}}})
        self.assertIsNone(await self.drain(w2, "call:signal", 2))
        # band foydalanuvchi
        await w3.send_json_to({"type": "call:invite", "to": b})
        self.assertIsNotNone(await self.drain(w3, "call:busy"))
        await w2.send_json_to({"type": "call:accept", "to": a})
        self.assertIsNotNone(await self.drain(w1, "call:accepted"))
        await w1.send_json_to({"type": "call:signal", "to": b, "data": {"description": {"type": "offer", "sdp": "v=0"}}})
        sig = await self.drain(w2, "call:signal")
        self.assertEqual((sig["from"], sig["data"]["description"]["type"]), (a, "offer"))
        # begona uchinchi tomonga va noto'g'ri shaklga signal o'tmaydi
        await w1.send_json_to({"type": "call:signal", "to": t, "data": {"candidate": {"candidate": "x"}}})
        self.assertIsNone(await self.drain(w3, "call:signal", 2))
        await w1.send_json_to({"type": "call:signal", "to": b, "data": {"description": {"type": "evil", "sdp": "x"}}})
        self.assertIsNone(await self.drain(w2, "call:signal", 2))
        await w2.send_json_to({"type": "call:end", "to": a})
        self.assertIsNotNone(await self.drain(w1, "call:ended"))
        # rad etish
        await w1.send_json_to({"type": "call:invite", "to": b})
        await self.drain(w2, "call:incoming")
        await w2.send_json_to({"type": "call:reject", "to": a})
        self.assertIsNotNone(await self.drain(w1, "call:rejected"))
        for w in (w1, w2, w3):
            await w.disconnect()

    async def test_event_rate_limit(self):
        _, w, _ = await self.conn(USER_PW, "Ali")
        for _ in range(40):
            await w.send_json_to({"type": "typing"})
        self.assertIsNotNone(await self.drain(w, "rate_limited", 60))
        await w.disconnect()
