"""Xabar yaratish/o'chirish, fayllar va sessiyalarni uzish. WebSocket guruhlariga yuboradi."""
import os

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.conf import settings
from django.template.loader import render_to_string
from django.utils import timezone

from .models import ChatSession, Message, StoredFile


def group_send(group, payload, close=False, skip=None):
    layer = get_channel_layer()
    async_to_sync(layer.group_send)(group, {"type": "chat.event", "payload": payload, "close": close, "skip": skip})


def presence_refresh():
    layer = get_channel_layer()
    async_to_sync(layer.group_send)("chat", {"type": "chat.presence"})


def message_html(m):
    return render_to_string("chat/_message.html", {"m": m, "me_sid": None})


def create_message(auth, kind, text="", file=None, sticker=None):
    m = Message.objects.create(session_id=auth.sid, name=auth.name, kind=kind, text=text, file=file, sticker=sticker)
    m = Message.objects.select_related("file", "sticker").get(pk=m.pk)
    group_send("chat", {"type": "message.new", "id": m.id, "html": message_html(m)})
    return m


def push_update(message_id):
    m = Message.objects.select_related("file", "sticker").filter(pk=message_id).first()
    if m:
        group_send("chat", {"type": "message.updated", "id": m.id, "html": message_html(m)})


def delete_stored_file(f: StoredFile):
    try:
        os.unlink(settings.UPLOAD_DIR / f.stored_name)
    except FileNotFoundError:
        pass
    f.delete()


def remove_message(message_id):
    m = Message.objects.select_related("file").filter(pk=message_id).first()
    if not m or m.deleted:
        return False
    if m.file:
        delete_stored_file(m.file)
    Message.objects.filter(pk=m.pk).update(deleted=True, text="", file=None, sticker=None)
    push_update(m.pk)
    return True


def kick_sessions(sids, reason):
    for sid in sids:
        group_send(f"s{sid}", {"type": "kicked", "reason": reason}, close=True)


def kill_password_sessions(pid, reason):
    ids = list(ChatSession.objects.filter(password_id=pid, revoked=False).values_list("id", flat=True))
    ChatSession.objects.filter(password_id=pid).update(revoked=True)
    kick_sessions(ids, reason)


def now():
    return timezone.now()


class UploadError(Exception):
    pass


def store_upload(f, directory, allowed, max_bytes):
    """Yuklangan faylni tekshirib, tasodifiy nom bilan saqlaydi. Noma'lum turlar .bin bo'lib saqlanadi."""
    from .security import MIME_BY_EXT, ext_allowed, ext_of, magic_ok, random_name, sanitize_filename

    ext = ext_of(f.name)
    known = ext in MIME_BY_EXT
    if not ext_allowed(allowed, ext):
        raise UploadError("Bu fayl turiga ruxsat yo'q")
    if f.size > max_bytes:
        raise UploadError(f"Fayl hajmi {round(max_bytes / 1048576, 1)} MB dan oshmasligi kerak")
    f.seek(0)
    head = f.read(4096)
    f.seek(0)
    if known and not magic_ok(ext, head):
        raise UploadError("Fayl ichidagi ma'lumot kengaytmaga mos kelmaydi. Fayl rad etildi")
    stored = random_name(ext if known else "bin")
    with open(directory / stored, "wb") as out:
        for chunk in f.chunks():
            out.write(chunk)
    return {"stored": stored, "mime": MIME_BY_EXT.get(ext, "application/octet-stream"),
            "size": f.size, "original": sanitize_filename(f.name)}


def save_file_row(info, auth):
    return StoredFile.objects.create(stored_name=info["stored"], original_name=info["original"], mime=info["mime"],
                                     size=info["size"], uploader_sid=auth.sid, uploader_name=auth.name)
