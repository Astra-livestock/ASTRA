"""Интеграционные тесты: полный workflow создание→прогон→метрики.

Используют реальную БД + Redis (через test settings) и CELERY_ALWAYS_EAGER —
задачи выполняются inline, но через full Celery pipeline.
"""
from __future__ import annotations

import io
import json
from pathlib import Path

import numpy as np
import pytest
from django.core.files.base import ContentFile
from PIL import Image

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cv.tests.factories import ModelVersionFactory
from apps.cv_lab.models import (
    LabAuditLog,
    LabDataset,
    LabDatasetItem,
    LabMetricSnapshot,
    LabRun,
    LabSession,
)

pytestmark = pytest.mark.django_db


def _make_jpeg_with_target(w: int = 64, h: int = 48) -> bytes:
    arr = np.full((h, w, 3), 100, dtype=np.uint8)
    arr[10:30, 20:50] = 240  # яркое пятно
    im = Image.fromarray(arr)
    buf = io.BytesIO()
    im.save(buf, format="JPEG")
    return buf.getvalue()


def _make_coco_with_image(tmp_path: Path):
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    img_bytes = _make_jpeg_with_target(64, 48)
    (images_dir / "img1.jpg").write_bytes(img_bytes)
    coco = {
        "categories": [{"id": 0, "name": "sheep"}],
        "images": [{"id": 1, "file_name": "img1.jpg", "width": 64, "height": 48}],
        "annotations": [
            {"id": 1, "image_id": 1, "category_id": 0, "bbox": [20, 10, 30, 20], "iscrowd": 0},
        ],
    }
    json_path = tmp_path / "ann.json"
    json_path.write_text(json.dumps(coco))
    return json_path, images_dir


class TestFullWorkflow:
    def test_dataset_import_run_metrics_audit(self, tmp_path):
        """Полный цикл: импорт COCO → run → metrics → audit log записан."""
        from apps.cv_lab.importers.coco import import_coco_json
        from apps.cv_lab.services.runner import execute_lab_run

        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        sess = LabSession.objects.create(tenant=t, name="e2e", created_by=u)

        # 1. Импорт датасета
        ds = LabDataset.objects.create(
            lab_session=sess, name="coco-e2e", kind=LabDataset.Kind.BBOX_DETECTION
        )
        json_path, images_dir = _make_coco_with_image(tmp_path)
        result = import_coco_json(dataset=ds, json_path=json_path, images_dir=images_dir)
        assert result["items"] == 1
        assert result["annotations"] == 1
        ds.refresh_from_db()
        assert ds.num_items == 1

        # 2. Создание и запуск прогона
        mv = ModelVersionFactory(weights_path="", config_json={"framework": "heuristic"})
        run = LabRun.objects.create(
            lab_session=sess, dataset=ds, model_version=mv,
            kind=LabRun.Kind.OFFLINE_DATASET,
            params_json={"iou_for_eval": 0.5},
        )
        summary = execute_lab_run(run.id)
        run.refresh_from_db()

        # 3. Проверки
        assert run.status == LabRun.Status.COMPLETED
        assert summary["n_frames"] == 1
        # Метрики созданы
        kinds = set(LabMetricSnapshot.objects.filter(run=run).values_list("kind", flat=True))
        assert {"technical", "behavioral", "detection"}.issubset(kinds)
        # InferenceRun (аудит) создан
        assert run.inference_run_id is not None

    def test_csv_then_evaluate_counting(self, tmp_path):
        """CSV-импорт счётчиков → counting-метрики на run."""
        from apps.cv.models import CountingSession, UploadedVideo
        from apps.cv_lab.importers.csv_counts import import_csv_counts
        from apps.cv_lab.services.counting_runner import evaluate_counting_for_run

        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        sess = LabSession.objects.create(tenant=t, name="csv-e2e", created_by=u)
        ds = LabDataset.objects.create(
            lab_session=sess, name="counts", kind=LabDataset.Kind.COUNTING_GT
        )

        # Видео + CountingSession с raw counts
        video = UploadedVideo.objects.create(
            tenant=t, original_name="v.mp4", size_bytes=10
        )
        from apps.cameras.tests.factories import CameraDeviceFactory
        from apps.core.tests.factories import SpeciesFactory

        cam = CameraDeviceFactory(tenant=t)
        sp = SpeciesFactory()
        cs = CountingSession.objects.create(
            tenant=t, camera=cam, species=sp,
            raw_count_in=10, raw_count_out=2,
            direction=CountingSession.Direction.INTO_PEN,
        )
        video.counting_session = cs
        video.save()

        # CSV: gt=12 in, 1 out → MAE for in: |10-12|=2, MAE for out: |2-1|=1
        csv = io.StringIO(f"video_id,gt_count_in,gt_count_out\n{video.id},12,1\n")
        import_result = import_csv_counts(dataset=ds, csv_source=csv)
        assert import_result["created"] == 1

        # Создаём run и оцениваем counting
        mv = ModelVersionFactory(weights_path="", config_json={"framework": "heuristic"})
        run = LabRun.objects.create(
            lab_session=sess, dataset=ds, model_version=mv,
            kind=LabRun.Kind.OFFLINE_VIDEO,
        )
        result = evaluate_counting_for_run(run.id)
        assert result["available"]
        # 1 видео: total_pred=12, total_gt=13, MAE=1
        assert result["mae_total"] == pytest.approx(1.0, abs=1e-6)

    def test_redis_progress_round_trip(self):
        from apps.cv_lab.services.runner import read_run_progress, report_run_progress

        report_run_progress("test-run-id-xyz", pct=42, stage="testing", extra={"k": "v"})
        payload = read_run_progress("test-run-id-xyz")
        assert payload is not None
        assert payload["pct"] == 42
        assert payload["stage"] == "testing"
        assert payload["k"] == "v"

    def test_audit_log_writes_on_session_create(self):
        from rest_framework.test import APIClient
        from rest_framework_simplejwt.tokens import RefreshToken

        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        refresh = RefreshToken.for_user(u)
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}")

        c.post(
            "/api/cv/lab/lab-sessions/",
            {"name": "audited-flow", "kind": "offline_video"},
            format="json",
        )
        logs = LabAuditLog.objects.filter(action="lab_session.create")
        assert logs.count() >= 1
        log = logs.first()
        assert log.user_id == u.id
        assert log.payload_json.get("name") == "audited-flow"

    def test_promote_difficult_creates_items(self):
        """DifficultFrame → LabDatasetItem через promote-task (CELERY_EAGER)."""
        from apps.cv.models import DifficultFrame, UploadedVideo
        from apps.cv_lab.services.difficult_to_dataset import promote_difficult_frames

        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        sess = LabSession.objects.create(tenant=t, name="df-e2e", created_by=u)
        ds = LabDataset.objects.create(lab_session=sess, name="promoted")
        video = UploadedVideo.objects.create(tenant=t, original_name="v.mp4", size_bytes=10)

        for i in range(3):
            df = DifficultFrame(
                tenant=t,
                uploaded_video=video,
                frame_index=i,
                timestamp_sec=float(i),
                confidence=0.3,
                reason=DifficultFrame.Reason.LOW_CONFIDENCE,
            )
            df.preview_image.save(
                f"df_{i}.jpg",
                ContentFile(_make_jpeg_with_target()),
                save=False,
            )
            df.save()

        result = promote_difficult_frames(dataset=ds, limit=10)
        assert result["created"] == 3
        assert LabDatasetItem.objects.filter(dataset=ds).count() == 3

    def test_full_audit_chain_session_dataset_run(self):
        """Сессия → датасет → run = ≥3 записи в audit log."""
        from rest_framework.test import APIClient
        from rest_framework_simplejwt.tokens import RefreshToken

        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        refresh = RefreshToken.for_user(u)
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}")

        # 1. Session
        r1 = c.post(
            "/api/cv/lab/lab-sessions/",
            {"name": "chain", "kind": "offline_video"}, format="json"
        )
        assert r1.status_code == 201
        sess_id = r1.json()["id"]

        # 2. Dataset
        r2 = c.post(
            "/api/cv/lab/datasets/",
            {"lab_session": sess_id, "name": "chain-ds", "kind": "bbox_detection"},
            format="json",
        )
        assert r2.status_code == 201

        # 3. Run
        mv = ModelVersionFactory()
        r3 = c.post(
            "/api/cv/lab/runs/",
            {
                "lab_session": sess_id,
                "dataset": r2.json()["id"],
                "model_version": str(mv.id),
                "kind": "offline_dataset",
            },
            format="json",
        )
        assert r3.status_code == 201

        # Проверим audit log
        actions = set(
            LabAuditLog.objects.filter(lab_session_id=sess_id).values_list("action", flat=True)
        )
        assert "lab_session.create" in actions
        assert "lab_dataset.create" in actions
        assert "lab_run.create" in actions
