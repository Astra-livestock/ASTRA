"""
Настройки для локальной разработки.
DEBUG=True, слабые пароли допустимы. База — PostgreSQL, как в production
(docker compose -f docker-compose.dev.yml up -d): SQLite не поддерживается.
"""
from .base import *  # noqa: F401,F403

DEBUG = True
# Читаемые логи в консоли (base выбирает формат по DEBUG из .env — здесь явно)
LOGGING["formatters"]["json"] = build_log_formatter(json=False)  # noqa: F405
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["localhost", "127.0.0.1", "[::1]"])  # noqa: F405

if not SECRET_KEY:  # noqa: F405
    SECRET_KEY = "django-insecure-local-development-only"

# Разрешить слабые пароли в dev
AUTH_PASSWORD_VALIDATORS = []

# Throttling отключен в dev
REST_FRAMEWORK["DEFAULT_THROTTLE_CLASSES"] = ()  # noqa: F405

# Email в консоль
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
