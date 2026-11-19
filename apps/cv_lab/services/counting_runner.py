"""Counting-runner: метрики подсчёта прохода для LabRun.

Для каждого LabCountingGT набора:
  * если у видео есть файл (и params_json.rerun_model не выключен) — модель
    прогона заново прогоняется по видео пайплайном АСТРА (трекер + линия),
    рабочие сессии подсчёта не создаются и не меняются;
  * иначе берутся сохранённые raw_count_in/out связанной сессии подсчёта.

Эталон из исправлений оператора (source=operator) по умолчанию исключается:
сравнение с ним проверяет модель против человека, видевшего её же результат.
Включить: params_json.include_operator_gt = true.
"""
from __future__ import annotations

import logging
from typing import Any

from apps.cv.models import CountingSession
from apps.cv.services import direction_mode_for

from ..metrics.counting import aggregate_counting_metrics, evaluate_counting
from ..models import LabCountingGT, LabMetricSnapshot, LabRun

logger = logging.getLogger(__name__)


def _video_path(gt: LabCountingGT) -> str | None:
    video = gt.source_video
    if video is None or not video.file:
        return None
    try:
        return video.file.path
    except (NotImplementedError, ValueError):  # удалённое хранилище или нет файла
        return None


def _zone_for(gt: LabCountingGT, cs: CountingSession | None, params: dict) -> dict | None:
    if params.get("zone_config"):
        return params["zone_config"]
    if cs is not None and cs.zone_config:
        return cs.zone_config
    return None


def evaluate_counting_for_run(run_id) -> dict[str, Any]:
    """Посчитать метрики подсчёта прохода для одного LabRun и сохранить снимок kind=counting."""
    run = LabRun.objects.select_related("dataset", "lab_session", "model_version").get(pk=run_id)
    if not run.dataset_id:
        return {"available": False, "reason": "run has no dataset"}
    params = run.params_json or {}

    gt_qs = LabCountingGT.objects.filter(dataset=run.dataset).select_related("source_video", "counting_session")
    excluded_operator = 0
    if not params.get("include_operator_gt"):
        excluded_operator = gt_qs.filter(source=LabCountingGT.Source.OPERATOR).count()
        gt_qs = gt_qs.exclude(source=LabCountingGT.Source.OPERATOR)
    gt_records = list(gt_qs)
    if not gt_records:
        return {"available": False, "reason": "no LabCountingGT", "excluded_operator_gt": excluded_operator}

    detector = None
    per_video: list[dict] = []
    for gt in gt_records:
        cs: CountingSession | None = gt.counting_session
        if cs is None and gt.source_video_id is not None:
            cs = getattr(gt.source_video, "counting_session", None)

        path = _video_path(gt) if params.get("rerun_model", True) else None
        zone = _zone_for(gt, cs, params)
        if path and zone:
            from .passage import evaluate_video_counting
            from .runner import _load_detector, effective_model_config

            if detector is None:
                detector = _load_detector(run.model_version, effective_model_config(run))
            result = evaluate_video_counting(
                path, detector, zone,
                direction_mode=params.get("direction_mode") or (direction_mode_for(cs.direction) if cs else "into_pen"),
                keep_classes=params.get("keep_classes"),
                min_score=float(params.get("count_conf", 0.25)),
                frame_skip=int(params.get("frame_skip", 1)),
            )
            pred_in, pred_out, pred_source = result["count_in"], result["count_out"], "model_rerun"
        elif cs is not None:
            pred_in, pred_out, pred_source = int(cs.raw_count_in or 0), int(cs.raw_count_out or 0), "session"
        else:
            continue

        row = evaluate_counting(
            pred_count_in=pred_in, pred_count_out=pred_out,
            gt_count_in=int(gt.gt_count_in or 0), gt_count_out=int(gt.gt_count_out or 0),
        )
        row.update({"gt_id": str(gt.id), "gt_source": gt.source, "pred_source": pred_source,
                    "video": str(gt.source_video_id) if gt.source_video_id else None})
        per_video.append(row)

    if not per_video:
        return {"available": False, "reason": "no matched counting sessions"}

    agg = aggregate_counting_metrics(per_video)
    totals_gt = [p["gt_count_in"] + p["gt_count_out"] for p in per_video]
    ape = [p["total_abs_err"] / g * 100.0 for p, g in zip(per_video, totals_gt, strict=True) if g > 0]
    agg["mape_total"] = (sum(ape) / len(ape)) if ape else None
    agg["excluded_operator_gt"] = excluded_operator
    LabMetricSnapshot.objects.update_or_create(
        run=run, kind=LabMetricSnapshot.Kind.COUNTING, defaults={"data_json": agg}
    )

    summary = dict(run.summary_json or {})
    summary.update(
        {
            "counting_mae_total": agg.get("mae_total"),
            "counting_mape_total": agg.get("mape_total"),
            "counting_rmse_total": agg.get("rmse_total"),
            "counting_direction_accuracy": agg.get("direction_accuracy"),
        }
    )
    run.summary_json = summary
    run.save(update_fields=["summary_json", "updated_at"])
    return agg
