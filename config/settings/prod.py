"""
Production hardened settings.
"""
from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F401,F403

DEBUG = False
# Формат логов определяется режимом prod, а не DEBUG из .env (.full-review OPS-M5)
LOGGING["formatters"]["json"] = build_log_formatter(json=True)  # noqa: F405

if not SECRET_KEY or SECRET_KEY.startswith("change-me"):  # noqa: F405
    raise ImproperlyConfigured(
        "SECRET_KEY не задан. В Docker он генерируется автоматически "
        "(scripts/entrypoint.sh); вне Docker задайте его в .env."
    )

# ---------------------------------------------------------------------------
# Security hardening (§12.2)
# ---------------------------------------------------------------------------
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")  # FIX P1-2
# За nginx: реальный IP клиента — в X-Real-IP (аудит, лимиты входа).
TRUST_X_REAL_IP = True
MEDIA_ACCEL_REDIRECT = True
SECURE_SSL_REDIRECT = True
# Healthcheck контейнера ходит на http://localhost:8000/api/livez/ — без
# исключения он получал 301, а curl -f считал это «здоров» (.full-review F-M1)
SECURE_REDIRECT_EXEMPT = [r"^api/livez/$"]
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

# ALLOWED_HOSTS — должен быть задан в .env, не ["*"]
assert "*" not in ALLOWED_HOSTS, "ALLOWED_HOSTS must be explicitly set in production"  # noqa: F405
