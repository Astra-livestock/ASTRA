"""
Custom JWT authentication с проверкой TokenBlacklist (§5.3).

Перед возвратом (user, validated_token) проверяем jti в Redis-кеше,
с fallback в PostgreSQL. Это даёт немедленный отзыв support/temp_admin/emergency
токенов без ожидания истечения срока access_token (8h).

Путь запроса:
    HTTP Authorization: Bearer <jwt>
    → BlacklistAwareJWTAuthentication.authenticate()
    → JWT validate (подпись, exp)
    → jti check: Redis TTL-cache → миссинг → PostgreSQL TokenBlacklist
    → 401 если отозван, иначе (user, token)
"""

from __future__ import annotations

import structlog
from django.core.cache import cache
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken

logger = structlog.get_logger(__name__)

_BLACKLIST_CACHE_PREFIX = "jwt:blacklist:"
_BLACKLIST_CACHE_TTL = 300  # 5 минут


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
    """JWTAuthentication + проверка custom TokenBlacklist (support/temp_admin/emergency)."""

    def get_validated_token(self, raw_token):
        validated = super().get_validated_token(raw_token)

        jti = validated.get("jti")
        if jti and _is_jti_blacklisted(str(jti)):
            logger.warning("jwt_token_blacklisted", jti=str(jti))
            raise InvalidToken({"detail": "Токен отозван.", "code": "token_revoked"})

        return validated
