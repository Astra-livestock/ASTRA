"""Counting-runner: расчёт метрик подсчёта для LabRun.

Используется как доп-шаг после execute_lab_run, когда у датасета есть
LabCountingGT (явный GT из CSV) либо когда нужно сопоставить prediction-counts
с CountingCorrection (proxy GT).

Логика — упрощённая: для каждого LabCountingGT.source_video.counting_session
берём raw_count_in/out (что насчитал алгоритм) и сравниваем с gt_count_in/out.
Не дублируем process_uploaded_video — используем уже сохранённые counts.
"""
from __future__ import annotations

import logging
from typing import Any

from apps.cv.models import CountingSession

from ..metrics.counting import aggregate_counting_metrics, evaluate_counting
from ..models import LabCountingGT, LabMetricSnapshot, LabRun

logger = logging.getLogger(__name__)


def evaluate_counting_for_run(run_id) -> dict[str, Any]:
    """Запустить counting-метрики для одного LabRun.

    1. Берёт все LabCountingGT, связанные с датасетом прогона.
    2. Для каждого GT находит соответствующий counting_session или uploaded_video.
    3. Извлекает raw_count_in/out (то что насчитал алгоритм).
    4. Считает метрики через evaluate_counting / aggregate_counting_metrics.
    5. Сохраняет LabMetricSnapshot(kind=counting).
    """
    run = LabRun.objects.select_related("dataset", "lab_session").get(pk=run_id)
    if not run.dataset_id:
        return {"available": False, "reason": "run has no dataset"}

    gt_records = list(
        LabCountingGT.objects.filter(dataset=run.dataset).select_related(
            "source_video", "counting_session"
        )
    )
    if not gt_records:
        return {"available": False, "reason": "no LabCountingGT"}

    per_video: list[dict] = []
    for gt in gt_records:
        # Найдём pred_count_in/out:
        # 1. Если есть CountingSession явно — берём raw из неё.
        # 2. Иначе — пытаемся через source_video.counting_session.
        cs: CountingSession | None = gt.counting_session
        if cs is None and gt.source_video_id is not None:
            cs = getattr(gt.source_video, "counting_session", None)
        if cs is None:
            continue

        pred_in = int(cs.raw_count_in or 0)
        pred_out = int(cs.raw_count_out or 0)
        per_video.append(
            evaluate_counting(
                pred_count_in=pred_in,
                pred_count_out=pred_out,
                gt_count_in=int(gt.gt_count_in or 0),
                gt_count_out=int(gt.gt_count_out or 0),
            )
        )

    if not per_video:
        return {"available": False, "reason": "no matched counting sessions"}

    agg = aggregate_counting_metrics(per_video)
    LabMetricSnapshot.objects.update_or_create(
        run=run, kind=LabMetricSnapshot.Kind.COUNTING, defaults={"data_json": agg}
    )

    # Обновим summary_json в LabRun
    if run.summary_json:
        summary = dict(run.summary_json)
    else:
        summary = {}
    summary.update(
        {
            "counting_mae_total": agg.get("mae_total"),
            "counting_rmse_total": agg.get("rmse_total"),
            "counting_direction_accuracy": agg.get("direction_accuracy"),
        }
    )
    run.summary_json = summary
    run.save(update_fields=["summary_json", "updated_at"])
    return agg
