"""Доступность шаблонов: статические проверки, которые не требуют браузера.

Полная проверка (axe-core в Chromium по всем страницам) — scripts/browser_smoke.py
и задача browser-smoke в CI. Здесь — быстрые правила, чтобы новые шаблоны не
возвращали исправленные нарушения:

* подпись поля (<label class="form-label">) связана с полем через for/id;
* у ссылки или кнопки, в которой только иконка, есть aria-label или title;
* у крестика закрытия (btn-close) есть aria-label;
* в base.html есть ссылка «Перейти к содержимому» и область <main id="main-content">.
"""
from __future__ import annotations

import re
from pathlib import Path

from django.conf import settings
from django.template.loader import render_to_string
from django.test import RequestFactory

TEMPLATES = sorted((Path(settings.BASE_DIR) / "templates").rglob("*.html"))
LABEL_THEN_CONTROL = re.compile(
    r'<label(?P<label>[^>]*)>(?:(?!</label>).)*</label>\s*<(?:input|select|textarea)\b(?P<ctrl>[^>]*)>', re.S)
ICON_ONLY = re.compile(r"<(a|button)\b([^>]*)>\s*<i\b[^>]*></i>\s*</\1>", re.S)
NAMED = re.compile(r"\b(aria-label|aria-labelledby|title)=")


def _rel(path: Path) -> str:
    return path.relative_to(settings.BASE_DIR).as_posix()


def test_templates_found():
    assert len(TEMPLATES) > 100


def test_form_labels_are_associated():
    bad = []
    for path in TEMPLATES:
        for m in LABEL_THEN_CONTROL.finditer(path.read_text(encoding="utf-8")):
            ctrl = m.group("ctrl")
            if re.search(r'type="(hidden|checkbox|radio|submit|button)"', ctrl):
                continue
            label_for = re.search(r'\bfor="([^"]+)"', m.group("label"))
            ctrl_id = re.search(r'\bid="([^"]+)"', ctrl)
            if not (label_for and ctrl_id and label_for.group(1) == ctrl_id.group(1)):
                bad.append(f"{_rel(path)}: {m.group(0)[:100]!r}")
    assert not bad, "Подпись не связана с полем (for=id):\n" + "\n".join(bad)


def test_icon_only_controls_have_names():
    bad = [f"{_rel(path)}: {m.group(0)[:100]!r}"
           for path in TEMPLATES
           for m in ICON_ONLY.finditer(path.read_text(encoding="utf-8"))
           if not NAMED.search(m.group(2))]
    assert not bad, "Ссылка или кнопка из одной иконки без aria-label/title:\n" + "\n".join(bad)


def test_close_buttons_have_names():
    bad = [f"{_rel(path)}: {tag[:100]!r}"
           for path in TEMPLATES
           for tag in re.findall(r"<button\b[^>]*\bbtn-close\b[^>]*>", path.read_text(encoding="utf-8"))
           if "aria-label=" not in tag]
    assert not bad, "\n".join(bad)


def test_detector_examples():
    assert LABEL_THEN_CONTROL.search('<label class="form-label">A</label>\n<input name="a">')
    assert ICON_ONLY.search('<a href="/x/" class="btn"><i class="bi bi-pencil"></i></a>')
    assert not NAMED.search(' href="/x/" class="btn"')


def test_base_has_skip_link_and_main(rf: RequestFactory):
    from django.contrib.auth.models import AnonymousUser

    request = rf.get("/")
    request.user = AnonymousUser()
    html = render_to_string("base.html", request=request)
    assert re.search(r'<a class="skip-link" href="#main-content">', html)
    assert html.index('class="skip-link"') < html.index('id="sidebar"')  # первая цель Tab
    assert len(re.findall(r"<main\b", html)) == 1
    assert '<main class="main-content" id="main-content" tabindex="-1">' in html


def test_each_page_has_one_main_heading():
    """У каждой страницы ровно один заголовок h1 (T-26, F-023 аудита): переход к
    главному заголовку экранным диктором. Размер задаёт класс (h4/h5)."""
    bad = []
    for path in TEMPLATES:
        text = path.read_text(encoding="utf-8")
        page = ("{% extends" in text and "{% block content %}" in text) or "<html" in text
        if not page or path.name == "base.html" or "_partials" in path.parts:
            continue
        count = text.count("<h1") + text.count("_partials/page_header.html")
        if count != 1:
            bad.append(f"{_rel(path)}: h1 — {count}")
    assert not bad, "\n".join(bad)
