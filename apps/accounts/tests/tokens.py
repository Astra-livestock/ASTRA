"""
Токены для API-тестов.

Служебные роли (support, temp_admin) принимаются только с токеном, подписанным
отдельным ключом SUPPORT_JWT_SIGNING_KEY и со scope=support (как выдаёт
issue_support_token); обычный токен для них — 401. bearer_token() выдаёт
каждой роли тот токен, с которым она реально работает.
"""
from rest_framework_simplejwt.tokens import AccessToken

from apps.accounts.authentication import SERVICE_ROLES, SUPPORT_SCOPE, support_token_backend


def bearer_token(user) -> str:
    token = AccessToken.for_user(user)
    if getattr(user, "role", "") in SERVICE_ROLES:
        backend = support_token_backend()
        assert backend is not None, "в тестовых настройках должен быть SUPPORT_JWT_SIGNING_KEY"
        token["scope"] = SUPPORT_SCOPE
        return backend.encode(token.payload)
    return str(token)
