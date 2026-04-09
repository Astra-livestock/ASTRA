"""
Настройки для локальной разработки.
DEBUG=True, слабые пароли OK, SQLite допускается для быстрого старта.
"""
from .base import *  # noqa: F401,F403

DEBUG = True

# Разрешить слабые пароли в dev
AUTH_PASSWORD_VALIDATORS = []

# Throttling отключен в dev
REST_FRAMEWORK["DEFAULT_THROTTLE_CLASSES"] = ()  # noqa: F405

# Email в консоль
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
