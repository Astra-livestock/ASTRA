"""Celery-задачи apps.cv_lab.

Этап 2: lab_extract_frames_task, lab_import_dataset_task.
Этап 3+: добавятся execute_lab_run_task, run_live_session_task, train_lab_model_task.
"""
from __future__ import annotations

import logging
from pathlib import Path

from celery import shared_task
from django.core.cache import cache

from .models import LabDataset

logger = logging.getLogger(__name__)


def _progress_key(dataset_id) -> str:
    return f"cv_lab:dataset:{dataset_id}:progress"


def report_dataset_progress(dataset_id, *, pct: int, stage: str, extra=None) -> None:
    payload = {"pct": int(max(0, min(100, pct))), "stage": stage}
    if extra:
        payload.update(extra)
    try:
        cache.set(_progress_key(dataset_id), payload, 60 * 60)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to publish dataset progress: %s", exc)


def read_dataset_progress(dataset_id) -> dict | None:
    try:
        return cache.get(_progress_key(dataset_id))
    except Exception:
        return None


@shared_task(bind=True, max_retries=1)
def lab_extract_frames_task(
    self,
    dataset_id: str,
    uploaded_video_id: str,
    every_n_frames: int = 30,
    max_frames: int | None = 200,
) -> dict:
    """Извлечь кадры из cv.UploadedVideo в LabDatasetItem."""
    from apps.cv.models import UploadedVideo

    from .services.frame_extractor import create_dataset_from_video

    dataset = LabDataset.objects.get(pk=dataset_id)
    video = UploadedVideo.objects.get(pk=uploaded_video_id)
    report_dataset_progress(dataset_id, pct=5, stage="started")
    try:
        result = create_dataset_from_video(
            dataset=dataset,
            uploaded_video=video,
            every_n_frames=every_n_frames,
            max_frames=max_frames,
        )
        report_dataset_progress(dataset_id, pct=100, stage="completed", extra=result)
        return result
    except Exception as exc:  # noqa: BLE001
        logger.exception("Frame extraction failed for dataset %s", dataset_id)
        report_dataset_progress(dataset_id, pct=100, stage="failed", extra={"error": str(exc)})
        raise


@shared_task(bind=True, max_retries=1, soft_time_limit=3600)
def execute_lab_run_task(self, run_id: str) -> dict:
    """Запустить execute_lab_run асинхронно. Идемпотентен по status."""
    from .models import LabRun
    from .services.runner import execute_lab_run

    run = LabRun.objects.get(pk=run_id)
    if run.status == LabRun.Status.RUNNING:
        logger.warning("LabRun %s already running, skipping retry", run_id)
        return run.summary_json
    run.celery_task_id = self.request.id or ""
    run.save(update_fields=["celery_task_id", "updated_at"])
    return execute_lab_run(run_id)


@shared_task(bind=True, max_retries=1, soft_time_limit=600)
def generate_lab_pdf_task(self, run_id: str) -> dict:
    """Генерация PDF-отчёта по LabRun (этап 6)."""
    from .services.report import render_run_pdf

    path = render_run_pdf(run_id)
    return {"report_pdf_path": path}


@shared_task(bind=True, max_retries=1)
def promote_difficult_frames_task(self, dataset_id: str, reason: str | None, limit: int) -> dict:
    """Перенос DifficultFrame → LabDatasetItem (этап 6)."""
    from .models import LabDataset
    from .services.difficult_to_dataset import promote_difficult_frames

    dataset = LabDataset.objects.get(pk=dataset_id)
    return promote_difficult_frames(dataset=dataset, reason=reason, limit=limit)


@shared_task(bind=True, max_retries=0, soft_time_limit=86400)
def train_lab_model_task(self, job_id: str) -> dict:
    """Дообучение модели (этап 7). Длинная задача, soft_time_limit = сутки."""
    from .models import LabTrainingJob
    from .training.yolo_trainer import execute_training_job

    job = LabTrainingJob.objects.get(pk=job_id)
    job.celery_task_id = self.request.id or ""
    job.save(update_fields=["celery_task_id"])
    return execute_training_job(job_id)


@shared_task(bind=True, max_retries=0, soft_time_limit=86400)
def run_live_session_task(self, live_session_id: str) -> dict:
    """Длинный live-режим. soft_time_limit подобран под суточный максимум.

    Реально цикл живёт session.duration_sec_target (default 60s), но Celery
    timeout оставлен большим для безопасных long-running setups.
    """
    from .models import LabLiveSession
    from .services.live_runner import run_live_session

    sess = LabLiveSession.objects.get(pk=live_session_id)
    sess.celery_task_id = self.request.id or ""
    sess.save(update_fields=["celery_task_id"])
    return run_live_session(live_session_id)


@shared_task(bind=True, max_retries=1)
def lab_import_dataset_task(self, dataset_id: str, file_path: str, kind: str) -> dict:
    """Импорт COCO/YOLO/VOC/CSV в датасет.

    kind: coco | yolo | voc | csv
    """
    from .importers import (
        import_coco_json,
        import_csv_counts,
        import_pascal_voc_zip,
        import_yolo_zip,
    )

    dataset = LabDataset.objects.get(pk=dataset_id)
    report_dataset_progress(dataset_id, pct=5, stage=f"import_{kind}_started")
    try:
        path = Path(file_path)
        if kind == "coco":
            res = import_coco_json(dataset=dataset, json_path=path)
        elif kind == "yolo":
            res = import_yolo_zip(dataset=dataset, zip_path=path)
        elif kind == "voc":
            res = import_pascal_voc_zip(dataset=dataset, zip_path=path)
        elif kind == "csv":
            res = import_csv_counts(dataset=dataset, csv_source=path)
        else:
            raise ValueError(f"Unknown import kind: {kind}")
        report_dataset_progress(dataset_id, pct=100, stage="completed", extra=res)
        return res
    except Exception as exc:  # noqa: BLE001
        logger.exception("Dataset import failed for %s (kind=%s)", dataset_id, kind)
        report_dataset_progress(dataset_id, pct=100, stage="failed", extra={"error": str(exc)})
        raise
    finally:
        # API кладёт загруженный файл во временный каталог: после импорта он не нужен.
        Path(file_path).unlink(missing_ok=True)
