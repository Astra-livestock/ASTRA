"""
Страж: каждый шаблон, на который ссылается код или другой шаблон, существует.

Страница с отсутствующим шаблоном падает с 500 только при открытии — тесты
конкретных view это пропускают, если страница не покрыта. Проверка статическая:
render(..., "x.html"), template_name = "x.html", {% extends/include "x.html" %}.
"""
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.template import TemplateDoesNotExist
from django.template.loader import get_template

ROOT = Path(settings.BASE_DIR)
PY_PATTERNS = [
    re.compile(r"""render(?:_to_string)?\(\s*(?:request\s*,\s*)?["']([\w/.-]+\.html)["']"""),
    re.compile(r"""template_name\s*=\s*["']([\w/.-]+\.html)["']"""),
    re.compile(r"""TemplateResponse\(\s*request\s*,\s*["']([\w/.-]+\.html)["']"""),
]
TPL_PATTERN = re.compile(r"""{%\s*(?:extends|include)\s+["']([\w/.-]+\.html)["']""")


def _references() -> set[tuple[str, str]]:
    refs: set[tuple[str, str]] = set()
    for py in (ROOT / "apps").rglob("*.py"):
        if "tests" in py.parts or "migrations" in py.parts:
            continue
        text = py.read_text(encoding="utf-8")
        for pattern in PY_PATTERNS:
            refs.update((m, str(py.relative_to(ROOT))) for m in pattern.findall(text))
    for tpl in (ROOT / "templates").rglob("*.html"):
        text = tpl.read_text(encoding="utf-8")
        refs.update((m, str(tpl.relative_to(ROOT))) for m in TPL_PATTERN.findall(text))
    return refs


def test_scanner_finds_references():
    names = {name for name, _ in _references()}
    assert {"base.html", "cis/dashboard.html", "iot/device_list.html"} <= names


@pytest.mark.parametrize(("name", "source"), sorted(_references()))
def test_referenced_template_exists(name, source):
    try:
        get_template(name)
    except TemplateDoesNotExist:
        pytest.fail(f"{source}: шаблон {name} не найден")
