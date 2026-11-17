"""Данные для JavaScript на страницах лаборатории CV — корректный JSON без XSS.

Раньше списки и словари Python выводились фильтром safe: в странице оказывался
repr Python (одинарные кавычки, None), JSON.parse падал — разметчик и графики
не работали, а имя класса из импортированного датасета могло закрыть <script>.
"""
from __future__ import annotations

import json
import re

import pytest

from apps.accounts.tests.factories import TenantFactory, UserFactory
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

EVIL = '</script><script>alert("x")</script>'


def _json_block(body: str, el_id: str):
    m = re.search(rf'<script id="{el_id}" type="application/json">(.*?)</script>', body, re.S)
    assert m, f"нет блока {el_id}"
    return json.loads(m.group(1))


@pytest.fixture
def env(client):
    tenant = TenantFactory()
    user = UserFactory(tenant=tenant, role="admin")
    client.force_login(user)
    sess = LabSession.objects.create(tenant=tenant, name="s", created_by=user)
    ds = LabDataset.objects.create(lab_session=sess, name="d", classes_json=[{"id": 0, "name": EVIL}])
    item = LabDatasetItem.objects.create(dataset=ds, frame_index=0, width=64, height=48)
    return client, sess, ds, item


def test_annotator_data_is_json_and_escaped(env):
    client, _, ds, item = env
    LabAnnotation.objects.create(item=item, class_id=0, class_name=EVIL,
                                 bbox_json={"abs": [1, 2, 10, 20], "visible": True, "note": None})
    body = client.get(f"/cv/lab/datasets/{ds.id}/annotator/{item.id}/").content.decode()
    data = _json_block(body, "annotatorData")
    assert data["item_id"] == str(item.id)
    assert data["image_url"] == ""
    assert (data["width"], data["height"]) == (64, 48)
    assert data["classes"] == [{"id": 0, "name": EVIL}]
    assert data["annotations"][0]["class_name"] == EVIL
    assert data["annotations"][0]["bbox_json"] == {"abs": [1, 2, 10, 20], "visible": True, "note": None}
    assert EVIL not in body  # имя класса не закрывает <script>
    assert body.count('class="list-group-item d-flex') == 1  # список классов в панели
    assert "&lt;/script&gt;&lt;script&gt;" in body


def test_training_metrics_are_json(env):
    client, sess, ds, _ = env
    job = LabTrainingJob.objects.create(lab_session=sess, base_model_version=ModelVersionFactory(), dataset=ds)
    LabTrainingMetric.objects.create(job=job, epoch=1, train_loss=0.5)
    LabTrainingMetric.objects.create(job=job, epoch=2, train_loss=float("nan"), val_loss=0.4)
    body = client.get(f"/cv/lab/training/{job.id}/").content.decode()
    data = _json_block(body, "trainMetricsData")
    assert [m["epoch"] for m in data] == [1, 2]
    assert data[0]["val_loss"] is None
    assert data[1]["train_loss"] is None  # NaN → null, иначе JSON.parse падает


def test_run_metrics_are_json(env):
    client, sess, ds, _ = env
    run = LabRun.objects.create(lab_session=sess, dataset=ds, model_version=ModelVersionFactory(),
                                kind=LabRun.Kind.OFFLINE_DATASET)
    body = client.get(f"/cv/lab/runs/{run.id}/").content.decode()
    assert _json_block(body, "runMetricsData") == {}
    # без метрик карточки показывают прочерк, а не пустое место
    assert body.count('<div class="stat-card__value">—</div>') == 8
    assert '<div class="stat-card__value"></div>' not in body
    run.summary_json = {"map_50": 0.5}
    run.save(update_fields=["summary_json"])
    body = client.get(f"/cv/lab/runs/{run.id}/").content.decode()
    assert '<div class="stat-card__value">0,500</div>' in body
    LabMetricSnapshot.objects.create(run=run, kind="detection", data_json={"map50": 0.5, "classes": [EVIL]})
    body = client.get(f"/cv/lab/runs/{run.id}/").content.decode()
    assert _json_block(body, "runMetricsData") == {"detection": {"map50": 0.5, "classes": [EVIL]}}
    assert EVIL not in body
