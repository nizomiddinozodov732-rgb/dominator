from django.db import models
from django.utils import timezone


class Password(models.Model):
    ROLES = [("admin", "Admin"), ("user", "Oddiy")]
    label = models.CharField(max_length=80)
    role = models.CharField(max_length=5, choices=ROLES)
    hash = models.CharField(max_length=255)
    lookup = models.CharField(max_length=64, unique=True)  # parolning HMAC-SHA256 kaliti (tez qidirish)
    expires_at = models.DateTimeField(null=True, blank=True)
    blocked = models.BooleanField(default=False)
    is_shared = models.BooleanField(default=False)  # barcha oddiy foydalanuvchilar uchun umumiy parol
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def expired(self):
        return bool(self.expires_at and self.expires_at <= timezone.now())

    @property
    def status(self):
        return "bloklangan" if self.blocked else "muddati tugagan" if self.expired else "faol"


class ChatSession(models.Model):
    name = models.CharField(max_length=32)
    password = models.ForeignKey(Password, on_delete=models.CASCADE, related_name="sessions")
    created_at = models.DateTimeField(auto_now_add=True)
    muted = models.BooleanField(default=False)
    mute_reason = models.CharField(max_length=120, blank=True)
    revoked = models.BooleanField(default=False)


class StoredFile(models.Model):
    stored_name = models.CharField(max_length=64, unique=True)
    original_name = models.CharField(max_length=120)
    mime = models.CharField(max_length=120)
    size = models.BigIntegerField()
    uploader_sid = models.IntegerField(null=True)
    uploader_name = models.CharField(max_length=32, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class Sticker(models.Model):
    name = models.CharField(max_length=80)
    stored_name = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)


class Message(models.Model):
    KINDS = [("text", "matn"), ("file", "fayl"), ("voice", "ovoz"), ("sticker", "stiker")]
    session_id = models.IntegerField()
    name = models.CharField(max_length=32)
    kind = models.CharField(max_length=8, choices=KINDS)
    text = models.TextField(blank=True)
    file = models.ForeignKey(StoredFile, null=True, blank=True, on_delete=models.SET_NULL)
    sticker = models.ForeignKey(Sticker, null=True, blank=True, on_delete=models.SET_NULL)
    deleted = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    edited_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]


class Setting(models.Model):
    key = models.CharField(max_length=40, primary_key=True)
    value = models.TextField()


class AuditEntry(models.Model):
    """Audit jurnali faqat qo'shiladi. Tahrirlash/o'chirish view'lari ATAYIN yo'q:
    jurnal xavfsizlik dalili, admin bo'lib kirgan hujumchi ham izini yo'qota olmasligi kerak."""
    ts = models.DateTimeField(default=timezone.now)
    actor = models.CharField(max_length=80)
    action = models.CharField(max_length=40)
    detail = models.CharField(max_length=300, blank=True)
    ip = models.CharField(max_length=45, blank=True)

    class Meta:
        ordering = ["-id"]
