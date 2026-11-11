"""
Все API-представления проверяют отзыв JWT (TokenBlacklist).

Обычный rest_framework_simplejwt.JWTAuthentication не знает о выходе и
отзыве токенов: представление с ним продолжало бы принимать отозванный
токен. Разрешены только сессия и BlacklistAwareJWTAuthentication.
"""
from django.urls import URLPattern, URLResolver, get_resolver
from rest_framework.authentication import SessionAuthentication

from apps.accounts.authentication import BlacklistAwareJWTAuthentication

ALLOWED = {SessionAuthentication, BlacklistAwareJWTAuthentication}


def _views(patterns):
    for p in patterns:
        if isinstance(p, URLResolver):
            yield from _views(p.url_patterns)
        elif isinstance(p, URLPattern):
            cls = getattr(p.callback, "cls", None) or getattr(p.callback, "view_class", None)
            if cls is not None and hasattr(cls, "authentication_classes"):
                yield str(p.pattern), cls


def test_every_api_view_uses_blacklist_aware_auth():
    offenders = sorted({
        f"{cls.__module__}.{cls.__name__}"
        for _, cls in _views(get_resolver().url_patterns)
        for auth in cls.authentication_classes
        if auth not in ALLOWED
    })
    assert offenders == []
