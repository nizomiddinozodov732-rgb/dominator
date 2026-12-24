from urllib.parse import urlparse

from django.http import HttpResponseForbidden

UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


class OriginCheckMiddleware:
    """CSRF'ga qo'shimcha himoya: o'zgartiruvchi so'rovlarda Origin (yoki Referer) Host bilan mos kelishi shart."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method in UNSAFE:
            src = request.META.get("HTTP_ORIGIN") or request.META.get("HTTP_REFERER", "")
            try:
                ok = bool(src) and urlparse(src).netloc == request.get_host()
            except Exception:
                ok = False
            if not ok:
                return HttpResponseForbidden("So'rov rad etildi")
        return self.get_response(request)


class SecurityHeadersMiddleware:
    """Qattiq CSP (faqat 'self') va Permissions-Policy."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        from django.conf import settings
        host = request.get_host()
        parts = [
            "default-src 'self'", "script-src 'self'", "style-src 'self'", "font-src 'self'",
            "img-src 'self' data: blob:", "media-src 'self' blob:",
            f"connect-src 'self' ws://{host} wss://{host}",
            "object-src 'none'", "frame-ancestors 'none'", "base-uri 'self'", "form-action 'self'",
        ]
        if not settings.DEBUG:
            parts.append("upgrade-insecure-requests")
        # Yuklangan fayllar o'zining "sandbox" CSP sini saqlaydi
        response.headers.setdefault("Content-Security-Policy", "; ".join(parts))
        response.headers["Permissions-Policy"] = "camera=(self), microphone=(self), display-capture=(self), geolocation=()"
        return response
