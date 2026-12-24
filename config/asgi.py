import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django_asgi = get_asgi_application()  # Django'ni birinchi yuklash shart

from channels.routing import ProtocolTypeRouter, URLRouter  # noqa: E402
from channels.sessions import SessionMiddlewareStack  # noqa: E402

from chat.routing import websocket_urlpatterns  # noqa: E402

application = ProtocolTypeRouter({
    "http": django_asgi,
    # Origin tekshiruvi va sessiya holati consumer ichida (chat/consumers.py)
    "websocket": SessionMiddlewareStack(URLRouter(websocket_urlpatterns)),
})
