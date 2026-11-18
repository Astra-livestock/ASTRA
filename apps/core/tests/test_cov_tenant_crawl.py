"""Перебор изоляции хозяйств (T-19 аудита).

Демо-хозяйство заполняется seed_test_data; второе хозяйство B пустое.
От имени администратора B:

* API: каждый список роутера (``*-list``), где у демо-хозяйства есть записи,
  не показывает B чужих записей; карточка чужой записи не открывается (GET),
  не меняется (PATCH) и не удаляется (DELETE);
* общие записи (видны обоим хозяйствам: породы, виды, базовые модели CV)
  B не может ни изменить, ни удалить;
* web: страницы демо-хозяйства с UUID в адресе (обход ссылок от «/») не
  открываются у B.

Новые ресурсы и страницы попадают в перебор автоматически.
"""
from __future__ import annotations

import re
from collections import deque

import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import URLPattern, URLResolver, get_resolver, reverse
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cv.tests.factories import ModelVersionFactory

pytestmark = pytest.mark.django_db

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
WRITE_OK = {200, 201, 202, 204}
WEB_SKIP = re.compile(r"^/(admin|api|static|media|i18n|jsi18n|sw\.js|manifest)|logout|\.(csv|xlsx|mp4|jpg|png)$")
# Страница ожидания PDF показывает только «отчёт готовится»; задача построения
# проверяет хозяйство и откажет (apps/analytics/tasks).
WEB_ALLOWED_200 = re.compile(r"^/analytics/pdf/animal/[0-9a-f-]{36}/$")


def _api_lists() -> list[str]:
    names = []

    def walk(patterns, prefix=""):
        for p in patterns:
            if isinstance(p, URLResolver):
                walk(p.url_patterns, prefix + str(p.pattern))
            elif isinstance(p, URLPattern) and p.name and p.name.endswith("-list"):
                route = prefix + str(p.pattern)
                if route.startswith("api/") and "<" not in route and "(?P" not in route:
                    names.append(p.name)

    walk(get_resolver().url_patterns)
    return sorted(set(names))


def _ids(resp) -> list[str]:
    if resp.status_code != 200 or "json" not in resp.get("Content-Type", ""):
        return []
    data = resp.json()
    rows = data.get("results", data) if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    return [str(r["id"]) for r in rows if isinstance(r, dict) and UUID.fullmatch(str(r.get("id", "")))]


@pytest.fixture
def farms():
    call_command("seed_test_data", "--allow-demo-passwords", verbosity=0)
    ModelVersionFactory(name="base-detector")  # общая базовая модель, как на сервере
    a = User.objects.get(email="admin@astra.local")
    other = TenantFactory(species_modules=list(a.tenant.species_modules))
    b = UserFactory(tenant=other, role="admin")
    ca, cb = APIClient(), APIClient()
    ca.force_authenticate(a)
    cb.force_authenticate(b)
    return a, b, ca, cb


def test_api_isolation_crawl(farms):
    a, b, ca, cb = farms
    problems, checked, shared_names = [], 0, set()
    for name in _api_lists():
        url = reverse(name)
        ids_a = _ids(ca.get(url))
        if not ids_a:
            continue
        checked += 1
        visible_b = set(_ids(cb.get(url)))
        own = [i for i in ids_a if i not in visible_b]
        shared = [i for i in ids_a if i in visible_b]
        if own:
            detail = f"{url}{own[0]}/"
            for method in ("get", "patch", "delete"):
                code = getattr(cb, method)(detail, {}, format="json").status_code
                if code in WRITE_OK:
                    problems.append(f"{name}: {method.upper()} чужой записи -> {code}")
        if shared:
            shared_names.add(name)
            detail = f"{url}{shared[0]}/"
            for method in ("patch", "delete"):
                code = getattr(cb, method)(detail, {}, format="json").status_code
                if code in WRITE_OK:
                    problems.append(f"{name}: {method.upper()} общей записи -> {code}")
    assert not problems, "\n".join(problems)
    # перебор не должен «пройти» на пустых данных
    assert checked >= 30, checked
    assert {"breeds-list", "species-list", "model-version-list"} <= shared_names, shared_names


def test_web_isolation_crawl(farms):
    a, b, _, _ = farms
    ca, cb = Client(), Client()
    ca.force_login(a)
    cb.force_login(b)
    seen, queue, pages = set(), deque(["/"]), []
    while queue and len(seen) < 600:
        url = queue.popleft()
        if url in seen or WEB_SKIP.search(url):
            continue
        seen.add(url)
        r = ca.get(url)
        if r.status_code != 200 or "text/html" not in r.get("Content-Type", ""):
            continue
        pages.append(url)
        queue.extend(link for link in re.findall(r'href="(/[^"#?]*)"', r.content.decode()) if link not in seen)
    with_uuid = [u for u in pages if UUID.search(u)]
    leaks = [u for u in with_uuid if not WEB_ALLOWED_200.match(u) and cb.get(u).status_code == 200]
    assert not leaks, "\n".join(leaks)
    assert len(with_uuid) >= 20, len(with_uuid)
