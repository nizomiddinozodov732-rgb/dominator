from dataclasses import dataclass
from datetime import timedelta
from functools import wraps

from django.http import JsonResponse
from django.shortcuts import redirect
from django.utils import timezone

from .models import ChatSession

SESSION_HOURS = 12


@dataclass
class ChatAuth:
    sid: int
    name: str
    role: str
    pid: int
    muted: bool
    mute_reason: str


def load_auth(sid):
    """Sessiya va parol holatini bazadan tekshiradi (har so'rovda va har WebSocket hodisasida)."""
    if not sid:
        return None
    s = ChatSession.objects.select_related("password").filter(pk=sid).first()
    if not s:
        return None
    p = s.password
    if s.revoked or p.blocked or p.expired:
        return None
    if s.created_at + timedelta(hours=SESSION_HOURS) <= timezone.now():
        return None
    return ChatAuth(s.id, s.name, p.role, p.id, s.muted, s.mute_reason)


def wants_json(request):
    return "application/json" in request.headers.get("Accept", "") or request.headers.get("X-Requested-With") == "fetch"


def chat_login_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        auth = load_auth(request.session.get("sid"))
        if not auth:
            request.session.flush()
            if wants_json(request) or request.method != "GET":
                return JsonResponse({"ok": False, "error": "Avval tizimga kiring"}, status=401)
            return redirect("login")
        request.chat = auth
        return view(request, *args, **kwargs)
    return wrapper


def admin_required(view):
    @wraps(view)
    @chat_login_required
    def wrapper(request, *args, **kwargs):
        if request.chat.role != "admin":
            from django.http import HttpResponseForbidden
            return HttpResponseForbidden("Ruxsat yo'q")
        return view(request, *args, **kwargs)
    return wrapper
