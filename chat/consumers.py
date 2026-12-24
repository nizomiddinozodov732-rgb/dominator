"""WebSocket: real vaqtli xabarlar, onlayn ro'yxat, "yozmoqda", WebRTC signalizatsiyasi.
Bitta jarayonda ishlaydi (InMemoryChannelLayer): ONLINE va CALLS xotirada saqlanadi."""
import asyncio
import json
import time
from collections import deque
from urllib.parse import urlparse

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer

from .auth import load_auth
from .models import ChatSession

ONLINE = {}  # sid -> {"name", "role", "channels": set}
CALLS = {}   # sid -> {"peer", "state": "ringing"|"active", "caller": bool, "video": bool}
EVENTS = {"typing", "call:invite", "call:accept", "call:reject", "call:end", "call:signal"}


def int_id(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None


@database_sync_to_async
def _session_sid(scope):
    return scope["session"].get("sid")


@database_sync_to_async
def _auth(sid):
    return load_auth(sid)


@database_sync_to_async
def _presence_list():
    muted = set(ChatSession.objects.filter(id__in=list(ONLINE), muted=True).values_list("id", flat=True))
    return [{"sid": sid, "name": o["name"], "role": o["role"], "muted": sid in muted} for sid, o in ONLINE.items()]


class ChatConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        # Origin Host bilan mos kelishi shart (CSRF himoyasi)
        h = dict(self.scope["headers"])
        origin = h.get(b"origin", b"").decode()
        host = h.get(b"host", b"").decode()
        if not origin or urlparse(origin).netloc != host:
            return await self.close(code=4403)
        auth = await _auth(await _session_sid(self.scope))
        if not auth:
            return await self.close(code=4401)
        self.sid, self.auth = auth.sid, auth
        self.hits = deque()
        await self.accept()
        await self.channel_layer.group_add("chat", self.channel_name)
        await self.channel_layer.group_add(f"s{self.sid}", self.channel_name)
        entry = ONLINE.setdefault(self.sid, {"name": auth.name, "role": auth.role, "channels": set()})
        entry["channels"].add(self.channel_name)
        await self.channel_layer.group_send("chat", {"type": "chat.presence"})
        self.sweeper = asyncio.create_task(self._sweep())

    async def _sweep(self):
        """Har 30 soniyada: muddati tugagan/bloklangan sessiyani uzish."""
        while True:
            await asyncio.sleep(30)
            if not await _auth(self.sid):
                await self.send_json({"type": "kicked", "reason": "Sessiya tugadi"})
                return await self.close()

    async def disconnect(self, code):
        if not hasattr(self, "sid"):
            return
        self.sweeper.cancel()
        await self.channel_layer.group_discard("chat", self.channel_name)
        await self.channel_layer.group_discard(f"s{self.sid}", self.channel_name)
        entry = ONLINE.get(self.sid)
        if entry:
            entry["channels"].discard(self.channel_name)
            if not entry["channels"]:
                ONLINE.pop(self.sid, None)
                await self._end_call(self.sid)
        await self.channel_layer.group_send("chat", {"type": "chat.presence"})

    # ---- guruhdan kelgan hodisalar ----
    async def chat_event(self, event):
        if event.get("skip") == self.sid:
            return
        await self.send_json(event["payload"])
        if event.get("close"):
            await self.close()

    async def chat_presence(self, event):
        await self.send_json({"type": "presence", "list": await _presence_list()})

    # ---- klientdan kelgan hodisalar ----
    async def receive(self, text_data=None, bytes_data=None):
        if not text_data or len(text_data) > 70000:
            return
        try:
            content = json.loads(text_data)
        except ValueError:
            return
        if not isinstance(content, dict) or content.get("type") not in EVENTS:
            return
        now = time.monotonic()
        while self.hits and now - self.hits[0] > 10:
            self.hits.popleft()
        if len(self.hits) >= 30:  # 10 soniyada 30 ta
            return await self.send_json({"type": "rate_limited"})
        self.hits.append(now)
        fresh = await _auth(self.sid)
        if not fresh:
            await self.send_json({"type": "kicked", "reason": "Sessiya tugadi"})
            return await self.close()
        self.auth = fresh
        await getattr(self, "on_" + content["type"].replace(":", "_"))(content)

    async def on_typing(self, d):
        if not self.auth.muted:
            await self.channel_layer.group_send("chat", {"type": "chat.event", "skip": self.sid, "close": False,
                                                        "payload": {"type": "typing", "sid": self.sid, "name": self.auth.name}})

    # ---- qo'ng'iroq (faqat 1-ga-1) ----
    async def _to(self, sid, payload):
        await self.channel_layer.group_send(f"s{sid}", {"type": "chat.event", "payload": payload, "close": False, "skip": None})

    async def _end_call(self, sid):
        c = CALLS.pop(sid, None)
        if not c:
            return
        other = CALLS.get(c["peer"])
        if other and other["peer"] == sid:
            CALLS.pop(c["peer"], None)
            await self._to(c["peer"], {"type": "call:ended", "from": sid})

    async def on_call_invite(self, d):
        to, me = int_id(d.get("to")), self.sid
        video = bool(d.get("video"))
        if not to or to == me or to not in ONLINE:
            return await self.send_json({"type": "call:unavailable", "to": to})
        if me in CALLS or to in CALLS:
            return await self.send_json({"type": "call:busy", "to": to})
        CALLS[me] = {"peer": to, "state": "ringing", "caller": True, "video": video}
        CALLS[to] = {"peer": me, "state": "ringing", "caller": False, "video": video}
        await self._to(to, {"type": "call:incoming", "from": me, "name": self.auth.name, "video": video})
        await self.send_json({"type": "call:ringing", "to": to})

    async def on_call_accept(self, d):
        to, mine = int_id(d.get("to")), CALLS.get(self.sid)
        if not to or not mine or mine["peer"] != to or mine["caller"] or mine["state"] != "ringing":
            return
        mine["state"] = "active"
        if to in CALLS:
            CALLS[to]["state"] = "active"
        await self._to(to, {"type": "call:accepted", "from": self.sid, "name": self.auth.name})

    async def on_call_reject(self, d):
        to, mine = int_id(d.get("to")), CALLS.get(self.sid)
        if not to or not mine or mine["peer"] != to:
            return
        CALLS.pop(self.sid, None)
        CALLS.pop(to, None)
        await self._to(to, {"type": "call:rejected", "from": self.sid})

    async def on_call_end(self, d):
        to, mine = int_id(d.get("to")), CALLS.get(self.sid)
        if to and mine and mine["peer"] == to:
            await self._end_call(self.sid)

    async def on_call_signal(self, d):
        to, mine = int_id(d.get("to")), CALLS.get(self.sid)
        # Faqat faol qo'ng'iroqdagi juftlik o'rtasida va faqat kutilgan shaklda
        if not to or not mine or mine["peer"] != to or mine["state"] != "active":
            return
        data = d.get("data")
        out = None
        if isinstance(data, dict):
            desc = data.get("description")
            cand = data.get("candidate")
            if (isinstance(desc, dict) and desc.get("type") in ("offer", "answer")
                    and isinstance(desc.get("sdp"), str) and len(desc["sdp"]) < 60000):
                out = {"description": {"type": desc["type"], "sdp": desc["sdp"]}}
            elif isinstance(cand, dict) and len(json.dumps(cand)) < 4000:
                out = {"candidate": cand}
        if out:
            await self._to(to, {"type": "call:signal", "from": self.sid, "data": out})
