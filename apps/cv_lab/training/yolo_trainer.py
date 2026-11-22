"""Обучение и дообучение детектора YOLO (Ultralytics).

Выполняется только в образе обучения (сервис celery-trainer, очередь
cv_lab_training): ultralytics распространяется под AGPL-3.0, PyTorch тяжёлый —
в основной образ они не входят (docs/CV.md, «Обучение и лицензии»).

Конвейер:
  1. LabDataset → формат YOLO с отдельной валидационной выборкой (dataset_export).
  2. Базовые веса: .pt родительской модели (если модель уже дообучалась) или
     предобученная YOLO (params_json.pretrained, по умолчанию yolo11n.pt).
  3. ultralytics.YOLO(base).train(...); метрики каждой эпохи → LabTrainingMetric
     и MLflow.
  4. best.pt экспортируется в ONNX. Новая ModelVersion (status=draft):
     framework=onnx, weights_path относительно MEDIA_ROOT, output_format=yolo,
     имена классов — её запускает основной образ через ONNX Runtime
     (apps.cv.pipelines.registry), без PyTorch и Ultralytics.
"""
from __future__ import annotations

import contextlib
import logging
import shutil
from pathlib import Path

from django.conf import settings
from django.utils import timezone as dj_tz
from django.utils.translation import gettext

from apps.cv.models import ModelVersion

from ..models import LabTrainingJob, LabTrainingMetric

logger = logging.getLogger(__name__)


def _job_workdir(job_id) -> Path:
    p = Path(settings.MEDIA_ROOT) / "cv_lab" / "training" / str(job_id)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _yolo_callback(job: LabTrainingJob):
    """Возвращает callback для ultralytics — пишет LabTrainingMetric за эпоху."""

    def on_train_epoch_end(trainer):
        try:
            metrics = trainer.metrics or {}
            current = trainer.epoch + 1 if hasattr(trainer, "epoch") else 0
            train_loss = (
                trainer.loss_items[0].item()
                if hasattr(trainer, "loss_items") and hasattr(trainer.loss_items[0], "item")
                else None
            )
            val_loss = metrics.get("val/box_loss") or metrics.get("val/cls_loss")
            map_50 = metrics.get("metrics/mAP50(B)") or metrics.get("metrics/mAP_0.5")
            map_50_95 = metrics.get("metrics/mAP50-95(B)") or metrics.get("metrics/mAP_0.5:0.95")
            lr = None
            if hasattr(trainer, "optimizer") and trainer.optimizer is not None:
                lr = trainer.optimizer.param_groups[0].get("lr")

            LabTrainingMetric.objects.update_or_create(
                job=job,
                epoch=current,
                defaults={
                    "train_loss": float(train_loss) if train_loss is not None else None,
                    "val_loss": float(val_loss) if val_loss is not None else None,
                    "map_50": float(map_50) if map_50 is not None else None,
                    "map_50_95": float(map_50_95) if map_50_95 is not None else None,
                    "lr": float(lr) if lr is not None else None,
                    "extra_json": {k: float(v) for k, v in metrics.items() if isinstance(v, int | float)},
                },
            )
            job.current_epoch = current
            total_epochs = (job.params_json or {}).get("epochs", 1)
            job.progress_pct = min(99, int(100 * current / max(1, total_epochs)))
            job.save(update_fields=["current_epoch", "progress_pct", "updated_at"])

            # MLflow
            with contextlib.suppress(Exception):  # noqa: BLE001
                import mlflow

                mlflow.log_metrics(
                    {k: float(v) for k, v in metrics.items() if isinstance(v, int | float)},
                    step=current,
                )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Training callback failed: %s", exc)

    return on_train_epoch_end


def execute_training_job(job_id) -> dict:
    """Выполнить дообучение. Создаёт новую ModelVersion со status=draft."""
    job = LabTrainingJob.objects.select_related(
        "base_model_version", "dataset", "lab_session"
    ).get(pk=job_id)
    if job.status == LabTrainingJob.Status.RUNNING:
        logger.warning("Job %s already running, skip", job_id)
        return {}

    job.status = LabTrainingJob.Status.RUNNING
    job.started_at = dj_tz.now()
    job.save(update_fields=["status", "started_at"])

    try:
        return _execute_inner(job)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Training job %s failed", job_id)
        job.status = LabTrainingJob.Status.FAILED
        job.error_message = str(exc)[:5000]
        job.finished_at = dj_tz.now()
        job.save(update_fields=["status", "error_message", "finished_at"])
        raise


DEFAULT_PRETRAINED = "yolo11n.pt"
ONNX_OPSET = 12


def _onnx_output_format(path: Path) -> str:
    """Формат выхода экспортированной модели для модуля ONNX основного образа.

    NMS-free головы (YOLOv10, YOLO26) экспортируются с готовыми рамками —
    выход [1, max_det, 6]; обычный выход YOLO — [1, 4 + nc, N]. Если файл
    прочитать не удалось, остаётся обычный формат.
    """
    try:
        import onnxruntime as ort

        shape = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"]).get_outputs()[0].shape
    except Exception as exc:  # noqa: BLE001 — модель всё равно регистрируется, формат по умолчанию
        logger.warning("Не удалось прочитать выход ONNX %s: %s", path, exc)
        return "yolo"
    return "yolo_end2end" if len(shape) == 3 and shape[2] == 6 else "yolo"


def _media_relative(path: Path) -> str:
    """Путь относительно MEDIA_ROOT в формате POSIX (так хранится weights_path)."""
    return Path(path).resolve().relative_to(Path(settings.MEDIA_ROOT).resolve()).as_posix()


def _base_weights(job: LabTrainingJob) -> str:
    """Веса, с которых начинается обучение."""
    base = job.base_model_version
    cfg = base.config_json or {}
    for rel in (cfg.get("pt_weights"), base.weights_path):
        if rel and str(rel).endswith(".pt"):
            candidate = Path(settings.MEDIA_ROOT) / str(rel)
            if candidate.is_file():
                return str(candidate)
    # ONNX/эвристика не дообучаются — старт с предобученной YOLO (Ultralytics скачает веса)
    return str((job.params_json or {}).get("pretrained") or DEFAULT_PRETRAINED)


def best_epoch_metric(job: LabTrainingJob) -> LabTrainingMetric | None:
    """Эпоха, веса которой Ultralytics сохраняет как best.pt.

    Ultralytics выбирает лучшую эпоху по fitness = 0,1·mAP@0.5 + 0,9·mAP@[.5:.95];
    берём ту же эпоху, чтобы метрики в карточке относились к выгруженным весам.
    Если метрик валидации нет — последняя эпоха.
    """
    metrics = list(LabTrainingMetric.objects.filter(job=job).order_by("epoch"))
    scored = [m for m in metrics if m.map_50 is not None or m.map_50_95 is not None]
    if not scored:
        return metrics[-1] if metrics else None
    return max(scored, key=lambda m: (0.1 * (m.map_50 or 0.0) + 0.9 * (m.map_50_95 or 0.0), -m.epoch))


def _execute_inner(job: LabTrainingJob) -> dict:
    from ultralytics import YOLO

    from .dataset_export import export_dataset_to_yolo

    workdir = _job_workdir(job.id)
    export = export_dataset_to_yolo(job.dataset, workdir / "yolo")
    if export["n_images"] == 0:
        raise ValueError(gettext("Датасет пустой — нечего обучать."))
    if export["n_labels"] == 0:
        raise ValueError(gettext("В датасете нет размеченных объектов — нечего обучать."))

    params = job.params_json or {}
    epochs = int(params.get("epochs", 5))
    batch = int(params.get("batch_size", 4))
    imgsz = int(params.get("imgsz", 640))
    augment = bool(params.get("augment", True))
    seed = int(params.get("seed", 0))
    base_weights = _base_weights(job)
    from ..services.provenance import dataset_fingerprint

    dataset_fp = dataset_fingerprint(job.dataset)

    with contextlib.suppress(Exception):  # MLflow необязателен: без него обучение идёт
        import mlflow

        mlflow.set_tracking_uri(getattr(settings, "CV_LAB_MLFLOW_TRACKING_URI", ""))
        mlflow.set_experiment(f"cv_lab_training_{job.lab_session.tenant_id}")
        mlf_run = mlflow.start_run(run_name=f"train_{job.id}")
        job.mlflow_run_id = mlf_run.info.run_id
        mlflow.log_params({"base_model": str(job.base_model_version), "base_weights": Path(base_weights).name,
                           "epochs": epochs, "batch": batch, "imgsz": imgsz, "augment": augment, "seed": seed,
                           "n_train": export["n_train"], "n_val": export["n_val"]})

    model = YOLO(base_weights)
    model.add_callback("on_train_epoch_end", _yolo_callback(job))
    model.train(
        data=export["data_yaml"], epochs=epochs, batch=batch, imgsz=imgsz, augment=augment,
        project=str(workdir), name="run", exist_ok=True, verbose=False,
        seed=seed, deterministic=True,
    )

    best_pt = workdir / "run" / "weights" / "best.pt"
    if not best_pt.is_file():
        raise RuntimeError(gettext("Обучение завершилось без файла весов best.pt."))
    output_pt = workdir / "best.pt"
    shutil.copy(best_pt, output_pt)

    # ONNX для основного образа (ONNX Runtime): фиксированный вход imgsz×imgsz.
    # Ultralytics пишет .onnx рядом с весами — экспортируем из папки прогона.
    exported = YOLO(str(best_pt)).export(format="onnx", imgsz=imgsz, opset=ONNX_OPSET, dynamic=False)
    output_onnx = workdir / "best.onnx"
    shutil.copy(Path(str(exported)), output_onnx)

    base = job.base_model_version
    class_names = {str(i): name for i, name in enumerate(export["class_names"])}
    new_mv = ModelVersion.objects.create(
        # дообучена на кадрах хозяйства — видна только ему
        tenant=job.lab_session.tenant,
        name=base.name,
        version=f"{base.version or '0'}+ft.{job.id.hex[:6]}",
        task=ModelVersion.Task.DETECTION,
        framework="onnx",
        weights_path=_media_relative(output_onnx),
        device=base.device,
        config_json={
            "output_format": _onnx_output_format(output_onnx),
            "input_size": imgsz,
            "class_names": class_names,
            "pt_weights": _media_relative(output_pt),  # для следующего дообучения
            "parent": str(base.id),
            "training_job": str(job.id),
            "val_is_train": export["val_is_train"],
            "seed": seed,
            "dataset_sha256": dataset_fp["sha256"],
        },
        dataset_version=str(job.dataset_id),
        status=ModelVersion.Status.DRAFT,
        is_baseline=False,
    )
    job.output_model_version = new_mv
    job.status = LabTrainingJob.Status.COMPLETED
    job.progress_pct = 100
    job.finished_at = dj_tz.now()

    best = best_epoch_metric(job)
    job.best_metrics_json = {
        "epoch": best.epoch if best else None,
        "map_50": best.map_50 if best else None,
        "map_50_95": best.map_50_95 if best else None,
        "train_loss": best.train_loss if best else None,
        "val_loss": best.val_loss if best else None,
        "selection": "fitness = 0.1·mAP@0.5 + 0.9·mAP@[.5:.95]",
        "seed": seed,
        "dataset_sha256": dataset_fp["sha256"],
        "n_train": export["n_train"],
        "n_val": export["n_val"],
        # без отдельной выборки метрики завышены — показываем это в интерфейсе
        "val_is_train": export["val_is_train"],
    }
    job.save()

    with contextlib.suppress(Exception):
        import mlflow

        mlflow.end_run()
    return {
        "output_model_version_id": str(new_mv.id),
        "weights": new_mv.weights_path,
        "epochs_completed": job.current_epoch,
    }
