"""CSP без 'unsafe-inline' для скриптов (T-10, F-006 аудита).

Встроенный скрипт выполняется, только если у него nonce текущего ответа;
обработчики onclick="…" и ссылки javascript: браузер блокирует. Поэтому:

* заголовок содержит новый nonce на каждый ответ, 'unsafe-inline' — только для стилей;
* все встроенные <script> в шаблонах помечены nonce="{{ csp_nonce }}";
* в шаблонах нет атрибутов on…= и javascript:-ссылок (события — static/js/actions.js).
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.test import Client

from apps.accounts.tests.factories import UserFactory

TEMPLATES = sorted((Path(settings.BASE_DIR) / "templates").rglob("*.html"))
SCRIPT_TAG = re.compile(r"<script\b([^>]*)>")
INLINE_HANDLER = re.compile(r"""\son[a-z]+\s*=\s*["']""", re.I)


def _script_src(csp: str) -> str:
    return next(d for d in csp.split("; ") if d.startswith("script-src "))


@pytest.mark.django_db
def test_header_has_fresh_nonce_and_no_unsafe_inline_for_scripts():
    c = Client()
    first, second = c.get("/accounts/login/"), c.get("/accounts/login/")
    src1, src2 = _script_src(first["Content-Security-Policy"]), _script_src(second["Content-Security-Policy"])
    assert "'unsafe-inline'" not in src1 and "'unsafe-eval'" not in src1
    nonce1 = re.fullmatch(r"script-src 'self' 'nonce-([\w-]{20,})'", src1).group(1)
    nonce2 = re.fullmatch(r"script-src 'self' 'nonce-([\w-]{20,})'", src2).group(1)
    assert nonce1 != nonce2


@pytest.mark.django_db
def test_rendered_inline_scripts_carry_the_response_nonce(client):
    client.force_login(UserFactory(role="admin"))
    resp = client.get("/")
    nonce = re.search(r"'nonce-([\w-]+)'", resp["Content-Security-Policy"]).group(1)
    tags = SCRIPT_TAG.findall(resp.content.decode())
    inline = [t for t in tags if "src=" not in t and "application/json" not in t]
    assert inline, "на дашборде есть встроенные скрипты"
    assert all(f'nonce="{nonce}"' in t for t in inline), inline


def test_templates_inline_scripts_have_nonce():
    bad = []
    for path in TEMPLATES:
        for attrs in SCRIPT_TAG.findall(path.read_text(encoding="utf-8")):
            if "src=" in attrs or re.search(r'type="application/(ld\+)?json"', attrs):
                continue
            if 'nonce="{{ csp_nonce }}"' not in attrs:
                bad.append(f"{path.name}: <script{attrs}>")
    assert not bad, "\n".join(bad)


def test_templates_have_no_inline_handlers_or_javascript_urls():
    bad = []
    for path in TEMPLATES:
        text = path.read_text(encoding="utf-8")
        for m in INLINE_HANDLER.finditer(text):
            bad.append(f"{path.name}:{text.count(chr(10), 0, m.start()) + 1}: {text[m.start():m.start() + 60]!r}")
        if "javascript:" in text:
            bad.append(f"{path.name}: javascript:-ссылка")
    assert not bad, "Встроенные обработчики запрещены CSP (используйте data-action):\n" + "\n".join(bad)


def test_detector_examples():
    assert INLINE_HANDLER.search('<button onclick="x()">')
    assert INLINE_HANDLER.search("<img onerror='x()'>")
    assert not INLINE_HANDLER.search('<button data-action="x" data-online="1">')
