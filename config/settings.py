"""
Обратная совместимость: config.settings → config.settings.base.
Все новые точки входа используют config.settings.{dev,prod,test}.
"""
from .settings.base import *  # noqa: F401,F403

# Security hardening для обратной совместимости (когда settings указан напрямую)
if not DEBUG:  # noqa: F405
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
