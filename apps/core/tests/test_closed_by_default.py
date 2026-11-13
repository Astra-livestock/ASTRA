"""
«Закрыто по умолчанию» (.full-review F-L4).

LoginRequiredMiddleware (Django 5.1) здесь не подходит: он срабатывает до
аутентификации DRF и перенаправлял бы JWT-запросы API на страницу входа.
Та же гарантия обеспечивается тестом: каждый маршрут веб-интерфейса без
входа отвечает переходом на страницу входа (или 401/403/405). Новая
страница, забывшая @login_required/@permission_required, уронит этот тест.
"""
import uuid

import pytest
from django.urls import URLPattern, URLResolver, get_resolver

# Публичные по смыслу страницы: вход, регистрация хозяйства, сброс пароля, PWA-оболочка,
# проверки живости. Всё остальное — только после входа.
PUBLIC_PREFIXES = (
    "accounts/login/", "accounts/password/reset/", "accounts/register/", "login/",
    "manifest.json", "sw.js", "offline", "favicon", "robots.txt",
    "api/", "admin/",  # API защищено DRF-разрешениями (свои тесты), admin — Django admin
    "static/", "media/",  # media: доступ проверяет media_views (test_media_access)
    "__debug__/",
    "i18n/setlang/", "jsi18n/",  # выбор языка (в т.ч. на странице входа) и каталог строк для JS
)


def _walk(patterns, prefix=""):
    for p in patterns:
        route = prefix + str(p.pattern)
        if isinstance(p, URLResolver):
            yield from _walk(p.url_patterns, route)
        elif isinstance(p, URLPattern):
            yield route, p


def _concrete(route: str) -> str:
    """Подставить значения в <uuid:pk>, <int:id>, <str:x> и regex-группы."""
    import re

    route = re.sub(r"<uuid:\w+>", str(uuid.uuid4()), route)
    route = re.sub(r"<int:\w+>", "1", route)
    route = re.sub(r"<(?:str|slug|path):\w+>|<\w+>", "x", route)
    route = route.replace("^", "").replace("$", "")
    return "/" + route


WEB_ROUTES = sorted({
    _concrete(route) for route, _ in _walk(get_resolver().url_patterns)
    if not route.startswith(PUBLIC_PREFIXES) and "(?P" not in route
})


def test_web_routes_found():
    assert len(WEB_ROUTES) > 30


@pytest.mark.django_db
@pytest.mark.parametrize("url", WEB_ROUTES)
def test_web_route_requires_login(client, url):
    resp = client.get(url)
    if resp.status_code in (301, 302):
        assert "login" in resp["Location"], f"{url} → {resp['Location']}"
    else:
        assert resp.status_code in (401, 403, 404, 405), f"{url} открыт без входа: {resp.status_code}"
