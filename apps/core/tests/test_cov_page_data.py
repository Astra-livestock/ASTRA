"""Данные для JavaScript на всех страницах — корректный JSON, а не repr Python.

Обход интерфейса администратором демо-хозяйства (плюс данные лаборатории CV):
GET по ссылкам со страниц, начиная с дашборда. На каждой странице:

* каждый <script type="application/json"> разбирается json.loads;
* во встроенных скриптах нет None/True/False в роли значений — признак
  структуры Python, выведенной в JS (в JS это ReferenceError).

Так 100 % покрытия строк не пропустит дефект вида F-001 (страницы
лаборатории CV не работали, а тесты проверяли только код ответа).
"""
from __future__ import annotations

import json
import re
from collections import deque
from html import unescape

import pytest
from django.core.management import call_command

from apps.accounts.models import User
from apps.cv.tests.factories import ModelVersionFactory
from apps.cv_lab.models import (
    LabAnnotation,
    LabDataset,
    LabDatasetItem,
    LabMetricSnapshot,
    LabRun,
    LabSession,
    LabTrainingJob,
    LabTrainingMetric,
)

pytestmark = pytest.mark.django_db

MAX_PAGES = 400
# Не открывать: выход, служебная админка, API, файлы, скачивания и экспорт
SKIP = re.compile(r"^/(admin|api|media|static|i18n|jsi18n|sw\.js|manifest)|logout|/download/|/export|/pdf/|\.(csv|xlsx|pdf|mp4|jpg|png)$")
JSON_BLOCK = re.compile(r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', re.S)
INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)(?![^>]*application/json)[^>]*>(.*?)</script>", re.S)
# Значение None/True/False в списке или объекте — repr Python, а не JS
PY_REPR = re.compile(r"[:,\[]\s*(None|True|False)\s*[,}\]]")
HREF = re.compile(r'href="(/[^"#?]*)')


def _lab_data(tenant, user):
    sess = LabSession.objects.create(tenant=tenant, name="crawl", created_by=user)
    ds = LabDataset.objects.create(lab_session=sess, name="crawl", classes_json=[{"id": 0, "name": "sheep"}])
    item = LabDatasetItem.objects.create(dataset=ds, frame_index=0, width=64, height=48)
    LabAnnotation.objects.create(item=item, class_id=0, class_name="sheep", bbox_json={"abs": [1, 2, 10, 20]})
    mv = ModelVersionFactory()
    job = LabTrainingJob.objects.create(lab_session=sess, base_model_version=mv, dataset=ds)
    LabTrainingMetric.objects.create(job=job, epoch=1, train_loss=0.5, val_loss=None)
    run = LabRun.objects.create(lab_session=sess, dataset=ds, model_version=mv, kind=LabRun.Kind.OFFLINE_DATASET,
                                summary_json={"map_50": 0.5})
    LabMetricSnapshot.objects.create(run=run, kind="detection", data_json={"map50": 0.5, "flag": True, "x": None})


def _crawl(client):
    seen, queue, pages = set(), deque(["/"]), {}
    while queue and len(pages) < MAX_PAGES:
        url = queue.popleft()
        if url in seen or SKIP.search(url):
            continue
        seen.add(url)
        resp = client.get(url)
        if resp.status_code != 200 or "text/html" not in resp.get("Content-Type", ""):
            continue
        body = resp.content.decode()
        pages[url] = body
        for link in HREF.findall(body):
            if link not in seen:
                queue.append(link)
    return pages


def test_embedded_page_data_is_json(client):
    call_command("seed_test_data", "--allow-demo-passwords", verbosity=0)
    admin = User.objects.get(email="admin@astra.local")
    _lab_data(admin.tenant, admin)
    client.force_login(admin)

    pages = _crawl(client)
    # обход дошёл до основных разделов, включая страницы лаборатории CV с данными
    assert len(pages) > 60, sorted(pages)
    for must in ("/animals/", "/cv/lab/", "/cv/lab/datasets/", "/cv/lab/training/", "/cv/lab/runs/"):
        assert must in pages, must
    assert any("/annotator/" in u for u in pages)

    problems = []
    json_blocks = 0
    for url, body in pages.items():
        for raw in JSON_BLOCK.findall(body):
            json_blocks += 1
            try:
                json.loads(raw)
            except ValueError as exc:
                problems.append(f"{url}: JSON-блок не разбирается: {exc}: {raw[:80]!r}")
        for script in INLINE_SCRIPT.findall(body):
            m = PY_REPR.search(unescape(script))
            if m:
                problems.append(f"{url}: repr Python во встроенном скрипте: {script[max(0, m.start() - 40):m.end() + 40]!r}")
    assert json_blocks >= 3
    assert not problems, "\n".join(problems)


def test_detector_catches_python_repr():
    """Сам детектор: repr Python находится, обычный JS — нет."""
    assert PY_REPR.search("const d = [{'epoch': 1, 'val_loss': None}];")
    assert PY_REPR.search("const d = [True, False];")
    assert not PY_REPR.search("const d = {\"a\": null, \"b\": true, 'X-CSRFToken': t}; const None_x = 1;")
