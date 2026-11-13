"""
Английский интерфейс: переключатель, политика выбора языка, полнота каталога.

Веб — по cookie (по умолчанию русский, язык браузера не учитывается),
API — по Accept-Language. Отдельно проверяется, что в шаблонах не осталось
русского текста вне {% translate %} / {% blocktranslate %}, а в каталоге
нет непереведённых строк.
"""
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.test import RequestFactory
from django.urls import reverse
from django.utils import translation

from apps.core.i18n import (
    LANGUAGE_HEADER,
    LanguageMiddleware,
    activate_task_language,
    add_language_header,
    deactivate_task_language,
    language_for_request,
)

LOGIN_URL = "/accounts/login/"
CYR = re.compile(r"[А-Яа-яЁё]")


def _set_lang_cookie(client, code):
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = code


# ---------------------------------------------------------------- политика выбора языка

class TestLanguagePolicy:
    def setup_method(self):
        self.rf = RequestFactory()

    def test_web_default_is_russian_even_with_english_browser(self):
        req = self.rf.get("/animals/", HTTP_ACCEPT_LANGUAGE="en-US,en;q=0.9")
        assert language_for_request(req) == "ru"

    def test_cookie_wins_for_web(self):
        req = self.rf.get("/animals/")
        req.COOKIES[settings.LANGUAGE_COOKIE_NAME] = "en"
        assert language_for_request(req) == "en"

    def test_unknown_cookie_is_ignored(self):
        req = self.rf.get("/animals/")
        req.COOKIES[settings.LANGUAGE_COOKIE_NAME] = "de"
        assert language_for_request(req) == "ru"

    def test_api_follows_accept_language(self):
        req = self.rf.get("/api/animals/", HTTP_ACCEPT_LANGUAGE="en-US,en;q=0.9")
        assert language_for_request(req) == "en"

    def test_api_without_header_is_russian(self):
        req = self.rf.get("/api/animals/")
        assert language_for_request(req) == "ru"

    def test_middleware_sets_headers(self):
        req = self.rf.get("/animals/")
        req.COOKIES[settings.LANGUAGE_COOKIE_NAME] = "en"

        def view(request):
            from django.http import HttpResponse
            assert translation.get_language() == "en"
            return HttpResponse("ok")

        try:
            resp = LanguageMiddleware(view)(req)
        finally:
            translation.activate(settings.LANGUAGE_CODE)
        assert req.LANGUAGE_CODE == "en"
        assert resp["Content-Language"] == "en"
        assert "Cookie" in resp["Vary"] and "Accept-Language" in resp["Vary"]


# ---------------------------------------------------------------- страницы

@pytest.mark.django_db
class TestPages:
    def test_login_page_russian_by_default(self, client):
        body = client.get(LOGIN_URL, HTTP_ACCEPT_LANGUAGE="en").content.decode()
        assert '<html lang="ru">' in body
        assert "Войти" in body
        assert 'name="language" value="en"' in body  # переключатель на странице входа

    def test_login_page_english_by_cookie(self, client):
        _set_lang_cookie(client, "en")
        body = client.get(LOGIN_URL).content.decode()
        assert '<html lang="en">' in body
        assert "Sign in" in body
        assert "Войти" not in body

    def test_set_language_view_sets_cookie_and_redirects(self, client):
        resp = client.post(reverse("set_language"), {"language": "en", "next": LOGIN_URL})
        assert resp.status_code == 302
        assert resp["Location"] == LOGIN_URL
        assert resp.cookies[settings.LANGUAGE_COOKIE_NAME].value == "en"
        assert "Sign in" in client.get(LOGIN_URL).content.decode()

    def test_set_language_rejects_external_next(self, client):
        resp = client.post(reverse("set_language"), {"language": "en", "next": "https://evil.example/"})
        assert resp.status_code == 302
        assert "evil.example" not in resp["Location"]

    def test_authenticated_page_in_english(self, client, django_user_model):
        from apps.accounts.models import Tenant
        tenant = Tenant.objects.create(name="Farm EN")
        user = django_user_model.objects.create_user(
            email="en-admin@example.test", password="x-Strong-Pass-123", role="admin", tenant=tenant)
        client.force_login(user)
        _set_lang_cookie(client, "en")
        body = client.get(reverse("dashboard")).content.decode()
        assert "Dashboard" in body
        assert "Sign out" in body
        assert 'name="language" value="ru"' in body  # переключатель в меню

    def test_api_error_in_english(self, client):
        resp = client.post("/api/auth/login/", {"email": "nobody@example.test", "password": "wrong-pass-1"},
                           content_type="application/json", HTTP_ACCEPT_LANGUAGE="en")
        assert resp.status_code in (400, 401)
        assert "Invalid email or password." in resp.content.decode()
        assert resp["Content-Language"] == "en"

    def test_javascript_catalog(self, client):
        _set_lang_cookie(client, "en")
        resp = client.get(reverse("javascript-catalog"))
        assert resp.status_code == 200
        assert "Could not load the frame." in resp.content.decode()


# ---------------------------------------------------------------- Celery

class _Req:
    pass


class _Task:
    def __init__(self, language=None):
        self.request = _Req()
        if language:
            setattr(self.request, LANGUAGE_HEADER, language)


class TestCeleryLanguage:
    def test_publish_adds_current_language(self):
        headers = {}
        with translation.override("en"):
            add_language_header(headers=headers)
        assert headers[LANGUAGE_HEADER] == "en"

    def test_publish_keeps_existing_header_and_tolerates_none(self):
        headers = {LANGUAGE_HEADER: "ru"}
        with translation.override("en"):
            add_language_header(headers=headers)
        assert headers[LANGUAGE_HEADER] == "ru"
        add_language_header(headers=None)

    def test_prerun_activates_and_postrun_restores(self):
        task = _Task("en")
        with translation.override("ru"):
            activate_task_language(task=task)
            assert translation.get_language() == "en"
            deactivate_task_language(task=task)
            assert translation.get_language() == "ru"

    def test_header_from_request_headers_dict(self):
        task = _Task()
        task.request.headers = {LANGUAGE_HEADER: "en"}
        with translation.override("ru"):
            activate_task_language(task=task)
            assert translation.get_language() == "en"
            deactivate_task_language(task=task)

    def test_postrun_without_previous_language_deactivates(self):
        task = _Task("en")
        translation.deactivate_all()
        try:
            activate_task_language(task=task)
            assert translation.get_language() == "en"
            deactivate_task_language(task=task)
        finally:
            translation.activate(settings.LANGUAGE_CODE)

    def test_eager_without_header_keeps_caller_language(self):
        task = _Task()
        with translation.override("en"):
            activate_task_language(task=task)
            deactivate_task_language(task=task)
            assert translation.get_language() == "en"
        activate_task_language(task=None)
        deactivate_task_language(task=None)
        bad = _Task("de")
        activate_task_language(task=bad)
        deactivate_task_language(task=bad)


# ---------------------------------------------------------------- каталог и шаблоны

def _po_entries(path):
    text = Path(path).read_text(encoding="utf-8")
    entries = []
    for block in text.split("\n\n"):
        msgid = re.search(r'^msgid ((?:".*"\n?)+)', block, re.M)
        msgstr = re.search(r'^msgstr ((?:".*"\n?)+)', block, re.M)
        if not msgid or not msgstr:
            continue

        def join(m):
            return "".join(re.findall(r'"(.*)"', m.group(1)))
        entries.append((join(msgid), join(msgstr), "fuzzy" in block.split("msgid")[0]))
    return entries


@pytest.mark.parametrize("domain", ["django", "djangojs"])
def test_catalog_complete(domain):
    po = Path(settings.BASE_DIR) / "locale" / "en" / "LC_MESSAGES" / f"{domain}.po"
    mo = po.with_suffix(".mo")
    assert mo.exists(), f"нет {mo.name}: выполните compilemessages"
    entries = [e for e in _po_entries(po) if e[0]]
    assert entries
    missing = [msgid for msgid, msgstr, _ in entries if not msgstr]
    fuzzy = [msgid for msgid, _, is_fuzzy in entries if is_fuzzy]
    assert not missing, f"без перевода: {missing[:10]}"
    assert not fuzzy, f"неточные (fuzzy) переводы: {fuzzy[:10]}"


def test_translations_loaded():
    with translation.override("en"):
        assert translation.gettext("Животные") == "Animals"
        assert translation.gettext("Ветеринария") == "Veterinary"


_STRIP = [
    re.compile(r"{#.*?#}", re.S),
    re.compile(r"{%\s*comment\s*%}.*?{%\s*endcomment\s*%}", re.S),
    re.compile(r"<!--.*?-->", re.S),
    re.compile(r"{%\s*blocktranslate.*?{%\s*endblocktranslate\s*%}", re.S),
    re.compile(r"{%\s*translate\s+(\"[^\"]*\"|'[^']*').*?%}"),
    re.compile(r"_\((\"[^\"]*\"|'[^']*')\)"),
    re.compile(r"/\*.*?\*/", re.S),
    re.compile(r"(?<![:\"'])//[^\n]*"),
    # Коды колонок формата СЕЛЭКС — часть формата файла, не перевод
    re.compile(r"\b[А-ЯЁ][А-ЯЁ_]+\b"),
]


def test_templates_have_no_untranslated_russian():
    leftovers = []
    for path in sorted((Path(settings.BASE_DIR) / "templates").rglob("*.html")):
        text = path.read_text(encoding="utf-8")
        for rx in _STRIP:
            text = rx.sub("", text)
        for n, line in enumerate(text.splitlines(), 1):
            if CYR.search(line):
                leftovers.append(f"{path.name}:{n}: {line.strip()[:80]}")
    assert not leftovers, "русский текст без {% translate %}:\n" + "\n".join(leftovers[:20])
