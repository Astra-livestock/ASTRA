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
# HSTS включается только с настоящим сертификатом: с самоподписанным браузер
# запомнил бы HSTS и пользователи не смогли бы обойти предупреждение при смене
# сертификата (.full-review L-3). Для домена с сертификатом CA:
# SECURE_HSTS_SECONDS=31536000 в .env. preload — только для публичных доменов.
SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=0)  # noqa: F405
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

# ALLOWED_HOSTS — явный список (в compose: localhost,127.0.0.1,web + ваш адрес).
# Не assert: при python -O проверка исчезла бы (.full-review F-L1).
if not ALLOWED_HOSTS or "*" in ALLOWED_HOSTS:  # noqa: F405
    raise ImproperlyConfigured("ALLOWED_HOSTS должен быть задан явно (не пустой и без «*»).")

# API отдаёт только JSON: Browsable API (HTML-формы DRF) — только в разработке (F-L2)
REST_FRAMEWORK["DEFAULT_RENDERER_CLASSES"] = ("rest_framework.renderers.JSONRenderer",)  # noqa: F405

# Статика с хэшем содержимого в имени файла: nginx кэширует её «навсегда»
# (Cache-Control: immutable), а новая версия получает новое имя (P-L3)
STORAGES["staticfiles"] = {  # noqa: F405
    "BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage",
}
