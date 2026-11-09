"""
Тесты TokenBlacklist-пути отзыва (v4.5 §5.3).

Что закрывается:
    - BlacklistAwareJWTAuthentication отвергает jti из TokenBlacklist;
    - сигнал post_save(TokenBlacklist) закрывает cache-окно.
"""
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone
from rest_framework_simplejwt.exceptions import InvalidToken
from rest_framework_simplejwt.tokens import AccessToken

from apps.accounts.authentication import BlacklistAwareJWTAuthentication
from apps.accounts.tests.factories import UserFactory
from apps.licensing.models import TokenBlacklist


@pytest.mark.django_db
class TestBlacklistAwareJWT:
    def setup_method(self):
        cache.clear()

    def test_valid_token_passes(self):
        user = UserFactory()
        token = AccessToken.for_user(user)
        raw = str(token)

        auth = BlacklistAwareJWTAuthentication()
        validated = auth.get_validated_token(raw)
        assert str(validated["jti"]) == str(token["jti"])

    def test_revoked_token_rejected(self):
        user = UserFactory()
        token = AccessToken.for_user(user)
        raw = str(token)

        TokenBlacklist.objects.create(
            jti=str(token["jti"]),
            token_type="support",
            expires_at=timezone.now() + timedelta(hours=8),
            reason="test",
        )

        auth = BlacklistAwareJWTAuthentication()
        with pytest.raises(InvalidToken):
            auth.get_validated_token(raw)

    def test_signal_invalidates_cache_immediately(self):
        """post_save сигнал кладёт '1' в кеш до следующего запроса."""
        user = UserFactory()
        token = AccessToken.for_user(user)
        jti = str(token["jti"])

        # Заполняем кеш "безопасным" значением.
        cache.set(f"jwt:blacklist:{jti}", "0", 300)
        auth = BlacklistAwareJWTAuthentication()
        auth.get_validated_token(str(token))  # проходит

        # Отзываем — сигнал должен перезаписать кеш.
        TokenBlacklist.objects.create(
            jti=jti,
            token_type="support",
            expires_at=timezone.now() + timedelta(hours=8),
        )

        with pytest.raises(InvalidToken):
            auth.get_validated_token(str(token))
