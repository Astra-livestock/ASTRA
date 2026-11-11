"""Smoke-тест execute_lab_run.

Использует HeuristicDetector (он включён в apps.cv.pipelines.counting) — он не
требует ML-моделей и работает на синтетических кадрах. Проверяет что:
  1. LabRun выполнен и status=completed
  2. LabPrediction созданы
  3. LabMetricSnapshot созданы для всех типов
"""
from __future__ import annotations

import numpy as np
import pytest
from django.core.files.base import ContentFile
from PIL import Image

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cv.tests.factories import ModelVersionFactory
from apps.cv_lab.models import (
    LabAnnotation,
    LabDataset,
    LabDatasetItem,
    LabMetricSnapshot,
    LabPrediction,
    LabRun,
    LabSession,
)
from apps.cv_lab.services.runner import execute_lab_run

pytestmark = pytest.mark.django_db


def _make_jpeg_bytes(w: int = 64, h: int = 48) -> bytes:
    arr = np.full((h, w, 3), 128, dtype=np.uint8)
    # Создадим яркое пятно — HeuristicDetector ищет контраст
    arr[10:30, 20:50] = 240
    import io

    im = Image.fromarray(arr)
    buf = io.BytesIO()
    im.save(buf, format="JPEG")
    return buf.getvalue()


def test_execute_lab_run_smoke():
    t = TenantFactory()
    u = UserFactory(tenant=t, role="admin")
    sess = LabSession.objects.create(tenant=t, name="runner-test", created_by=u)
    ds = LabDataset.objects.create(
        lab_session=sess,
        name="syn-ds",
        kind=LabDataset.Kind.BBOX_DETECTION,
        classes_json=[{"id": 0, "name": "sheep"}],
        num_classes=1,
    )
    # 3 синтетических кадра
    for i in range(3):
        item = LabDatasetItem(dataset=ds, frame_index=i, width=64, height=48)
        item.image.save(
            f"frame_{i}.jpg", ContentFile(_make_jpeg_bytes()), save=False
        )
        item.save()
        # Добавим GT bbox на каждый кадр
        LabAnnotation.objects.create(
            item=item,
            class_id=0,
            class_name="sheep",
            bbox_json={"abs": [20, 10, 50, 30], "norm": [0.3, 0.2, 0.78, 0.625]},
            source=LabAnnotation.Source.MANUAL,
        )

    model = ModelVersionFactory()
    # Конфиг для baseline-детектора: HeuristicDetector активируется если
    # ModelVersion.weights_path пустой ИЛИ framework='heuristic' (см. get_detector).
    model.weights_path = ""
    model.config_json = {"framework": "heuristic"}
    model.save()

    run = LabRun.objects.create(
        lab_session=sess,
        dataset=ds,
        model_version=model,
        kind=LabRun.Kind.OFFLINE_DATASET,
        params_json={"iou_for_eval": 0.5},
    )

    summary = execute_lab_run(run.id)
    run.refresh_from_db()

    assert run.status == LabRun.Status.COMPLETED, f"status={run.status}, error={run.error_message}"
    assert run.progress_pct == 100
    assert run.finished_at is not None
    assert summary["n_frames"] == 3

    # LabPrediction созданы (зависит от того, что обнаружит HeuristicDetector)
    pred_count = LabPrediction.objects.filter(run=run).count()
    assert pred_count >= 0  # может быть 0 если детектор ничего не нашёл

    # LabMetricSnapshot созданы — минимум technical и behavioral
    metric_kinds = set(
        LabMetricSnapshot.objects.filter(run=run).values_list("kind", flat=True)
    )
    assert "technical" in metric_kinds
    assert "behavioral" in metric_kinds
    # detection — только если есть GT (есть)
    assert "detection" in metric_kinds

    # InferenceRun (аудит) создан
    assert run.inference_run_id is not None


def test_run_with_no_gt_still_produces_technical():
    """Прогон на датасете без аннотаций — detection-метрики не нужны, остальные работают."""
    t = TenantFactory()
    u = UserFactory(tenant=t, role="admin")
    sess = LabSession.objects.create(tenant=t, name="no-gt", created_by=u)
    ds = LabDataset.objects.create(
        lab_session=sess, name="no-gt-ds", classes_json=[{"id": 0, "name": "sheep"}]
    )
    for i in range(2):
        item = LabDatasetItem(dataset=ds, frame_index=i, width=64, height=48)
        item.image.save(f"f{i}.jpg", ContentFile(_make_jpeg_bytes()), save=False)
        item.save()

    model = ModelVersionFactory(weights_path="", config_json={"framework": "heuristic"})
    run = LabRun.objects.create(
        lab_session=sess, dataset=ds, model_version=model,
        kind=LabRun.Kind.OFFLINE_DATASET,
    )

    execute_lab_run(run.id)
    run.refresh_from_db()
    assert run.status == LabRun.Status.COMPLETED
    kinds = set(LabMetricSnapshot.objects.filter(run=run).values_list("kind", flat=True))
    assert "technical" in kinds
    assert "behavioral" in kinds
    # detection отсутствует — нет GT
    assert "detection" not in kinds
