"""Xavfsizlik yordamchilari: parol qidiruvi, validatsiya, fayl tekshiruvi, sozlamalar, audit, TURN."""
import base64
import hashlib
import hmac
import re
import secrets
import time

from django.conf import settings
from django.contrib.auth.hashers import PBKDF2PasswordHasher, check_password, make_password
from django.core.cache import cache
from django.utils import timezone

from .models import AuditEntry, Password, Setting


class FastPBKDF2PasswordHasher(PBKDF2PasswordHasher):
    iterations = 300_000


# ---------------- Parollar ----------------
def lookup_of(password: str) -> str:
    """Parolning HMAC-SHA256 kaliti: barcha hashlarni aylanib chiqmasdan tez topish uchun."""
    key = hashlib.sha256(b"pw-lookup|" + settings.SECRET_KEY.encode()).digest()
    return hmac.new(key, password.encode(), hashlib.sha256).hexdigest()


_DUMMY = None


def check_with_timing(password: str, row):
    """Parol topilmasa ham soxta hash bilan solishtiriladi (vaqt farqidan parol borligi bilinmasin)."""
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = make_password("dummy-password-for-timing")
    return check_password(password[:128], row.hash if row else _DUMMY)


def make_password_row(label, role, password, expires_at=None, is_shared=False):
    return Password.objects.create(label=label, role=role, hash=make_password(password),
                                   lookup=lookup_of(password), expires_at=expires_at, is_shared=is_shared)


def validate_password_text(pw, role):
    minimum = 12 if role == "admin" else 8
    if not isinstance(pw, str) or len(pw) < minimum or len(pw) > 128:
        return f"Parol {'admin uchun kamida 12' if role == 'admin' else 'kamida 8'} belgi bo'lishi kerak"
    return None


def active_admin_count(exclude_id=0):
    now = timezone.now()
    return (Password.objects.filter(role="admin", blocked=False).exclude(pk=exclude_id)
            .exclude(expires_at__lte=now).count())


# ---------------- Matn ----------------
def clean_name(raw):
    return re.sub(r"\s+", " ", raw).strip() if isinstance(raw, str) else ""


def valid_name(name):
    return 2 <= len(name) <= 32 and not re.search(r"[<>\x00-\x1f\x7f]", name)


def clean_text(raw, maximum):
    if not isinstance(raw, str):
        return None
    t = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", raw.replace("\r\n", "\n").replace("\r", "\n")).strip()
    return t if t and len(t) <= maximum else None


# ---------------- Fayllar ----------------
MIME_BY_EXT = {
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp",
    "mp3": "audio/mpeg", "wav": "audio/wav", "ogg": "audio/ogg", "m4a": "audio/mp4",
    "mp4": "video/mp4", "webm": "video/webm", "pdf": "application/pdf", "txt": "text/plain", "zip": "application/zip",
    "doc": "application/msword", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xls": "application/vnd.ms-excel", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "ppt": "application/vnd.ms-powerpoint", "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "odt": "application/vnd.oasis.opendocument.text", "ods": "application/vnd.oasis.opendocument.spreadsheet",
    "odp": "application/vnd.oasis.opendocument.presentation", "rtf": "application/rtf", "csv": "text/csv",
    "json": "application/json", "xml": "application/xml", "7z": "application/x-7z-compressed",
    "rar": "application/vnd.rar", "gz": "application/gzip", "tar": "application/x-tar",
}
VOICE_EXTS = ["webm", "ogg", "m4a", "mp4", "wav", "mp3"]
STICKER_EXTS = ["png", "webp", "gif", "jpg", "jpeg"]
STORED_RE = re.compile(r"^[a-f0-9]{32}\.[a-z0-9]{2,4}$")


def ext_of(name):
    m = re.search(r"\.([A-Za-z0-9]{1,10})$", name or "")
    return m.group(1).lower() if m else ""


def sanitize_filename(name):
    base = re.split(r"[\\/]", name or "fayl")[-1]
    base = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]", "_", base).strip()
    return (base or "fayl")[:100]


def random_name(ext=""):
    return secrets.token_hex(16) + ("." + ext if ext else "")


def magic_ok(ext, b: bytes) -> bool:
    """Fayl boshidagi baytlar kengaytmaga mosligini tekshiradi (ma'lum turlar uchun)."""
    def starts(*v): return len(b) >= len(v) and all(b[i] == x for i, x in enumerate(v))
    def ascii_at(off, s): return b[off:off + len(s)] == s.encode()
    if ext in ("jpg", "jpeg"): return starts(0xFF, 0xD8, 0xFF)
    if ext == "png": return starts(0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A)
    if ext == "gif": return ascii_at(0, "GIF87a") or ascii_at(0, "GIF89a")
    if ext == "webp": return ascii_at(0, "RIFF") and ascii_at(8, "WEBP")
    if ext == "wav": return ascii_at(0, "RIFF") and ascii_at(8, "WAVE")
    if ext == "mp3": return ascii_at(0, "ID3") or (len(b) > 1 and b[0] == 0xFF and (b[1] & 0xE0) == 0xE0)
    if ext == "ogg": return ascii_at(0, "OggS")
    if ext in ("m4a", "mp4"): return ascii_at(4, "ftyp")
    if ext == "webm": return starts(0x1A, 0x45, 0xDF, 0xA3)
    if ext == "pdf": return ascii_at(0, "%PDF-")
    if ext == "zip": return starts(0x50, 0x4B, 0x03, 0x04) or starts(0x50, 0x4B, 0x05, 0x06)
    if ext == "txt": return b"\x00" not in b
    return True  # ofis va boshqa turlar: faqat yuklab olish sifatida beriladi


# ---------------- Sozlamalar ----------------
SETTING_DEFS = {
    "max_file_mb": ("50", "Fayl hajmi chegarasi (MB, 1–50)"),
    "allowed_exts": ("*", "Ruxsat etilgan fayl turlari: * (hammasi) yoki vergul bilan, masalan: png,pdf,docx"),
    "max_message_len": ("4000", "Xabar uzunligi chegarasi (belgi, 100–10000)"),
}


def get_setting(key):
    s = Setting.objects.filter(pk=key).first()
    return s.value if s else SETTING_DEFS[key][0]


def set_setting(key, value):
    Setting.objects.update_or_create(key=key, defaults={"value": value})


def max_file_bytes():
    try:
        n = int(get_setting("max_file_mb"))
    except ValueError:
        n = 50
    return min(50, max(1, n)) * 1024 * 1024


def max_message_len():
    try:
        n = int(get_setting("max_message_len"))
    except ValueError:
        n = 4000
    return min(10000, max(100, n))


def allowed_exts():
    lst = [x.strip().lower() for x in get_setting("allowed_exts").split(",") if x.strip()]
    return ["*"] if not lst or "*" in lst else lst


def ext_allowed(lst, ext):
    return "*" in lst or ext in lst


# ---------------- Audit, IP, tezlik chegarasi ----------------
def client_ip(request):
    if settings.TRUST_PROXY:
        xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if xff:
            return xff.split(",")[-1].strip()
    return request.META.get("REMOTE_ADDR", "")


def audit(actor, action, detail="", ip=""):
    AuditEntry.objects.create(actor=str(actor)[:80], action=action, detail=str(detail)[:300], ip=ip or "")


def hit_limit(key, limit, window):
    """True qaytarsa chegara oshgan. Har chaqiriq urinish sifatida hisoblanadi."""
    cache.add(key, 0, window)
    try:
        return cache.incr(key) > limit
    except ValueError:
        cache.set(key, 1, window)
        return False


# ---------------- ICE (STUN/TURN) ----------------
def ice_servers(sid):
    ice = [{"urls": ["stun:stun.l.google.com:19302", "stun:stun1.l.google.com:19302", "stun:stun.cloudflare.com:3478"]}]
    import os
    urls = [u.strip() for u in os.environ.get("TURN_URL", "").split(",") if u.strip()]
    secret = os.environ.get("TURN_SECRET", "")
    if urls and secret:
        # TURN REST API (coturn use-auth-secret): vaqtinchalik login/parol, 1 soat
        username = f"{int(time.time()) + 3600}:{sid}"
        cred = base64.b64encode(hmac.new(secret.encode(), username.encode(), hashlib.sha1).digest()).decode()
        ice.append({"urls": urls, "username": username, "credential": cred})
    elif urls:
        ice.append({"urls": urls, "username": os.environ.get("TURN_USER", ""), "credential": os.environ.get("TURN_PASS", "")})
    return ice
