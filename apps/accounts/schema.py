"""Описание аутентификации API для OpenAPI-схемы (drf-spectacular, D-M2)."""
from drf_spectacular.contrib.rest_framework_simplejwt import SimpleJWTScheme


class BlacklistAwareJWTScheme(SimpleJWTScheme):
    """Bearer JWT (как у simplejwt) + отзыв по jti — для клиента схема та же."""

    target_class = "apps.accounts.authentication.BlacklistAwareJWTAuthentication"
    name = "jwtAuth"
