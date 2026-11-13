"""
JWT-аутентификация API: отзыв токенов (TokenBlacklist) и отдельный ключ
подписи для служебных токенов поддержки (§5.3, .full-review L-5).

Путь запроса:
    Authorization: Bearer <jwt>
    → подпись: обычный токен — SECRET_KEY (SIMPLE_JWT), служебный — SUPPORT_JWT_SIGNING_KEY
    → jti: Redis-кэш → PostgreSQL TokenBlacklist → 401, если отозван
    → роль: служебные роли (support, temp_admin) принимаются ТОЛЬКО со служебным
      токеном, а служебная метка scope=support — только с подписью служебного ключа.
"""

from __future__ import annotations

import structlog
from django.conf import settings
from django.core.cache import cache
from django.utils.translation import gettext
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.backends import TokenBackend
from rest_framework_simplejwt.exceptions import AuthenticationFailed, InvalidToken, TokenBackendError
from rest_framework_simplejwt.tokens import AccessToken

logger = structlog.get_logger(__name__)

_BLACKLIST_CACHE_PREFIX = "jwt:blacklist:"
_BLACKLIST_CACHE_TTL = 300  # 5 минут
SUPPORT_SCOPE = "support"
SERVICE_ROLES = frozenset({"support", "temp_admin"})


def support_token_backend() -> TokenBackend | None:
    key = getattr(settings, "SUPPORT_JWT_SIGNING_KEY", "")
    if not key:
        return None
    return TokenBackend(algorithm="HS256", signing_key=key)


def _is_jti_blacklisted(jti: str) -> bool:
    """Проверка jti: Redis-кеш → PostgreSQL. Результат кешируется на 5 минут."""
    cache_key = f"{_BLACKLIST_CACHE_PREFIX}{jti}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached == "1"

    from apps.licensing.models import TokenBlacklist

    revoked = TokenBlacklist.objects.filter(jti=jti).exists()
    cache.set(cache_key, "1" if revoked else "0", _BLACKLIST_CACHE_TTL)
    return revoked


class BlacklistAwareJWTAuthentication(JWTAuthentication):
    """JWTAuthentication + отзыв токенов + раздельные ключи пользовательских и служебных токенов."""

    def get_validated_token(self, raw_token):
        try:
            validated = super().get_validated_token(raw_token)
            if validated.get("scope") == SUPPORT_SCOPE:
                # служебная метка в токене, подписанном обычным ключом, — подделка
                raise InvalidToken({"detail": gettext("Служебный токен подписан не тем ключом."), "code": "bad_scope"})
            validated.support_verified = False
        except InvalidToken as normal_error:
            validated = self._validate_support_token(raw_token)
            if validated is None:
                raise normal_error
            validated.support_verified = True

        jti = validated.get("jti")
        if jti and _is_jti_blacklisted(str(jti)):
            logger.warning("jwt_token_blacklisted", jti=str(jti))
            raise InvalidToken({"detail": gettext("Токен отозван."), "code": "token_revoked"})
        return validated

    def _validate_support_token(self, raw_token):
        backend = support_token_backend()
        if backend is None:
            return None
        raw = raw_token.decode() if isinstance(raw_token, bytes) else raw_token
        try:
            payload = backend.decode(raw, verify=True)  # подпись + exp служебным ключом
        except TokenBackendError:
            return None
        if payload.get("scope") != SUPPORT_SCOPE:
            return None
        token = AccessToken(raw, verify=False)
        return token

    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        is_support = getattr(validated_token, "support_verified", False)
        if user.role in SERVICE_ROLES and not is_support:
            logger.warning("jwt_service_role_without_support_token", user_id=str(user.pk))
            raise AuthenticationFailed(gettext("Служебной роли нужен служебный токен."), code="support_token_required")
        if is_support and user.role not in SERVICE_ROLES:
            raise AuthenticationFailed(gettext("Служебный токен выдан не служебной учётной записи."), code="bad_scope")
        return user
