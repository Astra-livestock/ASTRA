"""execute_lab_run — основная функция офлайн-инференса с метриками.

Поток:
  1. Загружает детектор (cv.pipelines.counting.get_detector или ultralytics.YOLO напрямую).
  2. Итерирует кадры (из LabDataset.items или из UploadedVideo).
  3. На каждом кадре: замер latency + CPU/RAM/GPU через psutil/pynvml.
  4. Bulk-сохраняет LabPrediction (батчами по 500).
  5. После завершения: считает все 4 типа метрик через apps.cv_lab.metrics.
  6. Сохраняет LabMetricSnapshot.
  7. Создаёт cv.InferenceRun запись для аудита.
  8. Логирует параметры/метрики в MLflow (file-store).
"""
from __future__ import annotations

import contextlib
import logging
import time
from typing import Any

import psutil
from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone as dj_tz
from django.utils.translation import gettext

from apps.cv.models import InferenceRun, ModelVersion

from ..metrics import (
    compute_behavioral_metrics,
    compute_detection_metrics,
    compute_technical_metrics,
)
from ..metrics.class_policy import apply_class_policy, class_policy_from_params
from ..metrics.image_counting import evaluate_image_counts
from ..models import (
    LabAnnotation,
    LabDatasetItem,
    LabMetricSnapshot,
    LabPrediction,
    LabRun,
)

logger = logging.getLogger(__name__)


def _progress_key(run_id) -> str:
    return f"cv_lab:run:{run_id}:progress"


def report_run_progress(run_id, *, pct: int, stage: str, extra: dict | None = None) -> None:
    payload = {"pct": int(max(0, min(100, pct))), "stage": stage}
    if extra:
        payload.update(extra)
    try:
        cache.set(_progress_key(run_id), payload, 60 * 60)
    except Exception as exc:  # noqa: BLE001
        logger.warning("progress cache failed: %s", exc)


def read_run_progress(run_id) -> dict | None:
    try:
        return cache.get(_progress_key(run_id))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Системные метрики во время инференса
# ---------------------------------------------------------------------------
def _gpu_sample() -> tuple[float | None, float | None]:
    """(gpu_percent, vram_mb) или (None, None) если GPU нет."""
    try:
        import pynvml

        pynvml.nvmlInit()
        try:
            h = pynvml.nvmlDeviceGetHandleByIndex(0)
            util = pynvml.nvmlDeviceGetUtilizationRates(h)
            mem = pynvml.nvmlDeviceGetMemoryInfo(h)
            return float(util.gpu), float(mem.used / 1024 / 1024)
        finally:
            with contextlib.suppress(Exception):  # noqa: BLE001
                pynvml.nvmlShutdown()
    except Exception:  # noqa: BLE001
        return None, None


# ---------------------------------------------------------------------------
# Загрузка детектора
# ---------------------------------------------------------------------------
# mAP и кривая PR строятся по ранжированию всех предсказаний: детектор для
# оценки запускается на низком пороге, рабочий порог применяется уже к метрикам.
DEFAULT_EVAL_CONF = 0.001
DEFAULT_COUNT_CONF = 0.25


def effective_model_config(run: LabRun, score: float | None = None) -> dict:
    """Конфигурация модели для прогона: config_json модели, перекрытый params_json прогона.

    score — порог уверенности детектора; по умолчанию eval_conf прогона (0.001).
    Ключи порогов задаются для обоих бэкендов: ONNX (score_threshold, nms_iou)
    и Ultralytics (conf_threshold, iou_threshold).
    """
    params = run.params_json or {}
    config = dict(run.model_version.config_json or {})
    conf = float(score if score is not None else params.get("eval_conf", DEFAULT_EVAL_CONF))
    config["score_threshold"] = config["conf_threshold"] = conf
    if params.get("nms_iou") is not None:
        config["nms_iou"] = config["iou_threshold"] = float(params["nms_iou"])
    if params.get("input_size"):
        config["input_size"] = int(params["input_size"])
    return config


def _load_detector(model_version: ModelVersion, config: dict | None = None):
    """Универсальный загрузчик: пытается ultralytics → fallback на get_detector.

    config — эффективная конфигурация прогона; запись модели в БД не меняется.
    """
    if config is not None:
        import copy

        model_version = copy.copy(model_version)
        model_version.config_json = dict(config)
    weights_path = model_version.weights_path or ""
    framework = (model_version.config_json or {}).get("framework", "").lower()

    # Если фреймворк явно указан как ultralytics — используем YOLO API
    if framework == "ultralytics" and weights_path:
        try:
            from ultralytics import YOLO

            model = YOLO(weights_path)
            return _UltralyticsAdapter(model, model_version)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Ultralytics load failed, fallback to get_detector: %s", exc)

    # Fallback на стандартный get_detector (HeuristicDetector / ONNX / TorchScript)
    from apps.cv.pipelines.counting import get_detector

    return _GenericAdapter(get_detector(model_version))


class _UltralyticsAdapter:
    """Адаптер ultralytics.YOLO к интерфейсу .detect(rgb) → list[Detection]."""

    def __init__(self, model, model_version: ModelVersion):
        self.model = model
        self.config = model_version.config_json or {}
        self.conf = float(self.config.get("conf_threshold", 0.25))
        self.iou = float(self.config.get("iou_threshold", 0.45))

    def detect(self, rgb_image):
        results = self.model.predict(rgb_image, conf=self.conf, iou=self.iou, verbose=False)
        if not results:
            return []
        det = results[0]
        out = []
        if det.boxes is None or det.boxes.xyxy is None:
            return out
        for i in range(len(det.boxes)):
            x1, y1, x2, y2 = det.boxes.xyxy[i].cpu().numpy().tolist()
            score = float(det.boxes.conf[i].item())
            class_id = int(det.boxes.cls[i].item())
            class_name = det.names.get(class_id, f"class_{class_id}") if hasattr(det, "names") else f"class_{class_id}"
            out.append(_DetTuple((int(x1), int(y1), int(x2), int(y2)), score, class_id, class_name))
        return out


class _GenericAdapter:
    def __init__(self, detector):
        self.detector = detector

    def detect(self, rgb_image):
        return self.detector.detect(rgb_image)


class _DetTuple:
    __slots__ = ("bbox", "score", "class_id", "class_name")

    def __init__(self, bbox, score, class_id, class_name):
        self.bbox = bbox
        self.score = score
        self.class_id = class_id
        self.class_name = class_name


# ---------------------------------------------------------------------------
# Загрузка изображения из LabDatasetItem
# ---------------------------------------------------------------------------
def _load_image_rgb(item: LabDatasetItem):
    """Загрузить кадр в numpy RGB. Если файл недоступен — вернуть None."""
    if not item.image:
        return None
    import numpy as np
    from PIL import Image

    try:
        with item.image.open("rb") as f:
            with Image.open(f) as im:
                rgb = im.convert("RGB")
                return np.asarray(rgb, dtype=np.uint8)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to load image for item %s: %s", item.id, exc)
        return None


# ---------------------------------------------------------------------------
# Основной runner
# ---------------------------------------------------------------------------
def execute_lab_run(run_id) -> dict[str, Any]:
    """Выполнить прогон. Возвращает summary_json после завершения."""
    run = LabRun.objects.select_related(
        "dataset", "uploaded_video", "model_version", "lab_session"
    ).get(pk=run_id)
    if run.status == LabRun.Status.RUNNING:
        logger.warning("LabRun %s already running, skipping", run_id)
        return run.summary_json

    run.status = LabRun.Status.RUNNING
    run.progress_pct = 0
    run.started_at = dj_tz.now()
    run.error_message = ""
    run.save(update_fields=["status", "progress_pct", "started_at", "error_message", "updated_at"])
    report_run_progress(run.id, pct=2, stage="loading_model")

    try:
        return _execute_inner(run)
    except Exception as exc:  # noqa: BLE001
        logger.exception("LabRun %s failed", run_id)
        run.status = LabRun.Status.FAILED
        run.error_message = str(exc)[:5000]
        run.finished_at = dj_tz.now()
        run.save(update_fields=["status", "error_message", "finished_at", "updated_at"])
        report_run_progress(run.id, pct=100, stage="failed", extra={"error": str(exc)})
        raise


def _mlflow_start(run: LabRun) -> str | None:
    """Опциональный MLflow tracking (file-store)."""
    try:
        import mlflow
        from django.conf import settings

        mlflow.set_tracking_uri(getattr(settings, "CV_LAB_MLFLOW_TRACKING_URI", ""))
        mlflow.set_experiment(f"cv_lab_runs_{run.lab_session.tenant_id}")
        mlf_run = mlflow.start_run(run_name=f"lab_run_{run.id}")
        mlflow.log_params(
            {
                "model_name": run.model_version.name,
                "model_version": run.model_version.version,
                **{k: v for k, v in (run.params_json or {}).items() if isinstance(v, int | float | str | bool)},
            }
        )
        return mlf_run.info.run_id
    except Exception as exc:  # noqa: BLE001
        logger.debug("MLflow tracking disabled: %s", exc)
        return None


def _mlflow_log_metrics(metrics: dict, prefix: str = "") -> None:
    with contextlib.suppress(Exception):  # noqa: BLE001
        import mlflow

        flat = {}
        for k, v in metrics.items():
            if isinstance(v, int | float) and v is not None:
                flat[f"{prefix}{k}"] = float(v)
        if flat:
            mlflow.log_metrics(flat)
def _mlflow_end():
    with contextlib.suppress(Exception):  # noqa: BLE001
        import mlflow

        mlflow.end_run()
def _image_count_rows(items, preds_eval, gts_eval, count_conf: float, *, annotated: bool = False,
                      candidate_score: float | None = None) -> list[dict]:
    """Строки подсчёта по кадрам: эталон — gt_count кадра или число рамок разметки.

    annotated — набор размечен рамками: кадр без рамок означает «животных нет»
    (эталон 0), а не «эталона нет». weak — число рамок с уверенностью от
    candidate_score до рабочего порога count_conf (признак возможного недосчёта).
    """
    rows = []
    for idx, item in enumerate(items):
        if idx not in preds_eval:  # кадр не загрузился — в оценку не входит
            continue
        gts = gts_eval.get(idx, [])
        if item.gt_count is None and not gts and not annotated:
            continue  # нет эталона ни в каком виде
        scores = [float(p.get("score", 0.0)) for p in preds_eval[idx]]
        row = {
            "image": item.image.name.rsplit("/", 1)[-1] if item.image else str(item.id),
            "gt": item.gt_count if item.gt_count is not None else len(gts),
            "pred": sum(1 for s in scores if s >= count_conf),
            "tags": item.tags or [],
        }
        if candidate_score is not None:
            row["weak"] = sum(1 for s in scores if candidate_score <= s < count_conf)
        rows.append(row)
    return rows


def _execute_inner(run: LabRun) -> dict[str, Any]:
    params = run.params_json or {}
    effective_config = effective_model_config(run)
    detector = _load_detector(run.model_version, effective_config)
    proc = psutil.Process()
    proc.cpu_percent(interval=None)  # стартовое значение

    # 1. Сбор кадров для прогона
    if run.dataset_id:
        items = list(
            LabDatasetItem.objects.filter(dataset=run.dataset).order_by("frame_index")
        )
        total = len(items)
    elif run.uploaded_video_id:
        # Без датасета — используем UploadedVideo напрямую. Создадим лёгкий
        # in-memory список «виртуальных items» с image=None — изображения берём через
        # iter_video_frames внутри цикла.
        items = []
        total = 0
        # (Поддержка видео-источника будет расширена в этапе 4 — counting_runner.)
    else:
        raise ValueError(gettext("Для прогона нужен датасет или загруженное видео."))

    if total == 0:
        raise ValueError(gettext("Нет кадров для прогона."))

    mlflow_run_id = _mlflow_start(run)
    if mlflow_run_id:
        run.mlflow_run_id = mlflow_run_id

    # 2. Инференс
    latencies: list[float] = []
    cpu_samples: list[float] = []
    gpu_samples: list[float] = []
    ram_samples: list[float] = []
    vram_samples: list[float] = []
    predictions_buffer: list[LabPrediction] = []
    preds_per_image: dict[int, list[dict]] = {}

    # Очистим старые predictions если есть (re-run)
    LabPrediction.objects.filter(run=run).delete()
    LabMetricSnapshot.objects.filter(run=run).delete()

    for idx, item in enumerate(items):
        rgb = _load_image_rgb(item)
        if rgb is None:
            continue

        t0 = time.perf_counter()
        try:
            detections = detector.detect(rgb)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Detection failed for item %s: %s", item.id, exc)
            detections = []
        latency_ms = (time.perf_counter() - t0) * 1000.0
        latencies.append(latency_ms)

        # Ресурсы
        cpu_samples.append(proc.cpu_percent(interval=None))
        ram_samples.append(proc.memory_info().rss / 1024 / 1024)
        gpu_pct, vram_mb = _gpu_sample()
        if gpu_pct is not None:
            gpu_samples.append(gpu_pct)
        if vram_mb is not None:
            vram_samples.append(vram_mb)

        # Сохраним предсказания
        image_preds = []
        for det in detections:
            x1, y1, x2, y2 = det.bbox
            bbox_json = {
                "abs": [float(x1), float(y1), float(x2), float(y2)],
                "norm": [
                    float(x1) / max(1, item.width),
                    float(y1) / max(1, item.height),
                    float(x2) / max(1, item.width),
                    float(y2) / max(1, item.height),
                ],
            }
            pred = LabPrediction(
                run=run,
                item=item,
                frame_index=item.frame_index,
                bbox_json=bbox_json,
                score=float(det.score),
                class_id=int(det.class_id),
                class_name=str(det.class_name),
                latency_ms=latency_ms,
            )
            predictions_buffer.append(pred)
            image_preds.append({"bbox_json": bbox_json, "score": float(det.score), "class_id": int(det.class_id), "class_name": str(det.class_name)})

        preds_per_image[idx] = image_preds

        # Bulk сохраняем по 500
        if len(predictions_buffer) >= 500:
            LabPrediction.objects.bulk_create(predictions_buffer, batch_size=500)
            predictions_buffer = []

        # Прогресс
        if (idx + 1) % max(1, total // 20) == 0:
            pct = 5 + int(85 * (idx + 1) / total)
            report_run_progress(run.id, pct=pct, stage="inferring",
                                extra={"frame": idx + 1, "total": total})
            run.progress_pct = pct
            run.save(update_fields=["progress_pct", "updated_at"])

    if predictions_buffer:
        LabPrediction.objects.bulk_create(predictions_buffer, batch_size=500)

    # 3. Метрики
    report_run_progress(run.id, pct=92, stage="computing_metrics")

    # GT-аннотации (если датасет имеет разметку)
    gts_per_image: dict[int, list[dict]] = {}
    if run.dataset_id:
        anns_qs = LabAnnotation.objects.filter(item__dataset_id=run.dataset_id).values(
            "item_id", "class_id", "class_name", "bbox_json"
        )
        # mapping item_id -> idx в items
        item_id_to_idx = {it.id: i for i, it in enumerate(items)}
        for a in anns_qs:
            gt_idx = item_id_to_idx.get(a["item_id"])
            if gt_idx is None:
                continue
            gts_per_image.setdefault(gt_idx, []).append(
                {"bbox_json": a["bbox_json"], "class_id": a["class_id"], "class_name": a["class_name"]}
            )

    classes = (run.dataset.classes_json if run.dataset is not None else []) or [{"id": 0, "name": "object"}]
    iou_threshold = float(params.get("iou_for_eval", 0.5))
    count_conf = float(params.get("count_conf", DEFAULT_COUNT_CONF))
    policy = class_policy_from_params(params)
    preds_eval, gts_eval = apply_class_policy(preds_per_image, gts_per_image, policy)

    metrics_results: dict[str, dict] = {}
    if any(gts_eval.values()):
        det_metrics = compute_detection_metrics(
            preds_eval, gts_eval, classes, iou_threshold=iou_threshold, score_threshold=count_conf,
        )
        det_metrics["class_policy"] = policy
        metrics_results["detection"] = det_metrics
    candidate_score = float(params.get("candidate_score", getattr(settings, "CV_CANDIDATE_SCORE", 0.05)))
    image_rows = _image_count_rows(items, preds_eval, gts_eval, count_conf,
                                   annotated=any(gts_per_image.values()),
                                   candidate_score=min(candidate_score, count_conf))
    if image_rows:
        image_counting = evaluate_image_counts(image_rows)
        image_counting["count_conf"] = count_conf
        metrics_results["image_counting"] = image_counting
    tech_metrics = compute_technical_metrics(
        latencies,
        cpu_samples=cpu_samples,
        gpu_samples=gpu_samples,
        ram_mb_samples=ram_samples,
        vram_mb_samples=vram_samples,
    )
    metrics_results["technical"] = tech_metrics

    all_preds_flat: list[dict] = []
    for _, preds in preds_per_image.items():
        all_preds_flat.extend(preds)
    metrics_results["behavioral"] = compute_behavioral_metrics(all_preds_flat)

    # 4. Сохранение
    with transaction.atomic():
        for kind, data in metrics_results.items():
            LabMetricSnapshot.objects.update_or_create(
                run=run, kind=kind, defaults={"data_json": data}
            )

        # Summary для UI/stat-cards
        summary = {
            "n_frames": total,
            "n_predictions": int(LabPrediction.objects.filter(run=run).count()),
            "fps_p50": tech_metrics.get("fps", {}).get("p50"),
            "fps_p95": tech_metrics.get("fps", {}).get("p95"),
            "latency_p50_ms": tech_metrics.get("latency_ms", {}).get("median"),
            "latency_p95_ms": tech_metrics.get("latency_ms", {}).get("p95"),
        }
        if "detection" in metrics_results:
            d = metrics_results["detection"]
            summary.update(
                {
                    "precision": d.get("precision"),
                    "recall": d.get("recall"),
                    "f1": d.get("f1"),
                    "map_50": (d.get("map") or {}).get("map_50"),
                    "map_50_95": (d.get("map") or {}).get("map_50_95"),
                    "tp": d.get("tp"),
                    "fp": d.get("fp"),
                    "fn": d.get("fn"),
                }
            )
        if "image_counting" in metrics_results:
            ov = metrics_results["image_counting"]["overall"]
            summary.update({
                "count_mae": ov["mae"], "count_mape": ov["mape"], "count_rmse": ov["rmse"],
                "count_bias": ov["bias"], "count_n_images": ov["n_images"],
                "count_weak_share": ov.get("weak_share"), "count_no_candidate_images": ov.get("n_no_candidates"),
            })
        if "behavioral" in metrics_results:
            summary["confidence_avg"] = metrics_results["behavioral"].get("confidence_avg")

        from .provenance import run_provenance

        summary["provenance"] = run_provenance(
            run, effective_config=effective_config, class_policy=policy,
            thresholds={"eval_conf": effective_config["score_threshold"], "count_conf": count_conf,
                        "iou_for_eval": iou_threshold},
        )

        run.summary_json = summary
        run.status = LabRun.Status.COMPLETED
        run.progress_pct = 100
        run.finished_at = dj_tz.now()

        # Создадим InferenceRun запись (аудит)
        inf_run = InferenceRun.objects.create(
            tenant=run.lab_session.tenant,
            model_version=run.model_version,
            status=InferenceRun.Status.SUCCESS,
            started_at=run.started_at,
            finished_at=run.finished_at,
            duration_ms=int((run.finished_at - run.started_at).total_seconds() * 1000) if run.started_at else None,
            device=run.model_version.device,
            input_params=run.params_json or {},
            result_json=summary,
            initiated_by=run.lab_session.created_by,
        )
        run.inference_run = inf_run
        run.save()

    # MLflow финализация
    _mlflow_log_metrics({k: v for k, v in summary.items() if v is not None}, prefix="run.")
    _mlflow_end()

    report_run_progress(run.id, pct=100, stage="completed", extra=summary)
    return summary
