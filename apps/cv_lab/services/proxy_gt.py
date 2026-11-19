"""Proxy ground truth из существующих CountingCorrection.

Принцип: если оператор скорректировал результат CountingSession через UI
(`apps.cv.CountingCorrection`), это значит он считал, что эталонное значение —
`after_count_in / after_count_out`. Это «оператор-truth» — приближённый GT,
который можно использовать вместо явной разметки на счётчиках.
"""
from __future__ import annotations

from collections.abc import Iterable

from apps.cv.models import CountingCorrection, CountingSession

from ..models import LabCountingGT, LabDataset


def build_gt_from_corrections(
    *,
    dataset: LabDataset,
    sessions: Iterable[CountingSession] | None = None,
) -> dict:
    """Создать LabCountingGT из последних корректировок указанных сессий.

    Если sessions=None — берём все CountingSession текущего tenant'а с хотя бы
    одной корректировкой. Для каждой сессии берётся последняя корректировка —
    она отражает финальную оценку оператора.
    """
    tenant = dataset.lab_session.tenant
    qs = CountingSession.objects.filter(tenant=tenant)
    if sessions is not None:
        ids = [s.id for s in sessions]
        qs = qs.filter(id__in=ids)
    qs = qs.filter(corrections__isnull=False).distinct()

    created = 0
    skipped = 0
    for cs in qs:
        # qs отфильтрован по наличию корректировок — последняя есть всегда.
        last_corr = CountingCorrection.objects.filter(session=cs).latest("created_at")
        gt_in = int(last_corr.after_count_in or 0)
        gt_out = int(last_corr.after_count_out or 0)
        # Если уже есть запись для этой сессии в этом датасете — обновим.
        existing = LabCountingGT.objects.filter(dataset=dataset, counting_session=cs).first()
        if existing:
            existing.gt_count_in = gt_in
            existing.gt_count_out = gt_out
            existing.gt_total = gt_in + gt_out
            existing.notes = f"proxy from correction by {last_corr.corrected_by_id}"
            existing.source = LabCountingGT.Source.OPERATOR
            existing.save(update_fields=["gt_count_in", "gt_count_out", "gt_total", "notes", "source"])
        else:
            LabCountingGT.objects.create(
                dataset=dataset,
                counting_session=cs,
                gt_count_in=gt_in,
                gt_count_out=gt_out,
                gt_total=gt_in + gt_out,
                source=LabCountingGT.Source.OPERATOR,
                notes=f"proxy from correction by {last_corr.corrected_by_id}",
            )
            created += 1

    return {"created": created, "skipped": skipped}
