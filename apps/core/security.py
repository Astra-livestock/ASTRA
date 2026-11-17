"""
Заголовки безопасности для всех ответов Django.

Заголовки задаются здесь, в одном месте (nginx их больше не дублирует —
раньше Referrer-Policy приходил дважды с разными значениями).

Content-Security-Policy: все скрипты, стили и шрифты — со своего сервера
(библиотеки в static/vendor, CDN не используется). Встроенные скрипты
выполняются только с nonce текущего ответа (<script nonce="{{ csp_nonce }}">),
обработчики вида onclick="…" запрещены — события назначает static/js/actions.js
(data-action, data-autosubmit, data-confirm). Внедрённый в страницу <script>
без nonce браузер не выполнит. 'unsafe-inline' остался только для стилей
(атрибуты style в шаблонах). eval и внешние источники запрещены.
"""
import secrets

from django.conf import settings

DEFAULT_CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'nonce-{nonce}'",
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
        # Новый nonce на каждый ответ; шаблоны получают его как {{ csp_nonce }}
        request.csp_nonce = secrets.token_urlsafe(18)
        response = self.get_response(request)
        if self.csp:
            response.setdefault("Content-Security-Policy", self.csp.replace("{nonce}", request.csp_nonce))
        response.setdefault("Permissions-Policy", PERMISSIONS_POLICY)
        response.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        return response
