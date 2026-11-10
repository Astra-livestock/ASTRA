"""
Заголовки безопасности для всех ответов Django (.full-review M-8, L-3).

Заголовки задаются здесь, в одном месте (nginx их больше не дублирует —
раньше Referrer-Policy приходил дважды с разными значениями).

Content-Security-Policy: все скрипты, стили и шрифты — со своего сервера
(библиотеки в static/vendor, CDN не используется). 'unsafe-inline' для
script/style пока нужен встроенным в шаблоны скриптам; внешние источники и
eval запрещены, что закрывает основной класс XSS-нагрузок из сторонних доменов.
"""
from django.conf import settings

DEFAULT_CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "font-src 'self'",
    "connect-src 'self'",
    "media-src 'self' blob:",  # камера PWA-сканера
    "worker-src 'self'",
    "manifest-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])

PERMISSIONS_POLICY = "camera=(self), microphone=(), geolocation=(), payment=(), usb=()"


class SecurityHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        self.csp = getattr(settings, "CONTENT_SECURITY_POLICY", DEFAULT_CSP)

    def __call__(self, request):
        response = self.get_response(request)
        if self.csp:
            response.setdefault("Content-Security-Policy", self.csp)
        response.setdefault("Permissions-Policy", PERMISSIONS_POLICY)
        response.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        return response
