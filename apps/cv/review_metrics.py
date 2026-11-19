"""Качество процесса проверки подсчётов: как часто и насколько оператор правит модель.

Единица наблюдения — сессия подсчёта, переданная на проверку
(review_requested_at задан). По каждой сессии:
  * ожидание проверки — reviewed_at − review_requested_at;
  * исход — подтверждено без изменений / исправлено / отклонено / ещё ждёт;
  * величина правки — |учётное вошло − насчитано вошло| + |… вышло|;
  * причины правок из журнала исправлений;
  * результат сверки с учётом (если задана целевая группа).

Сводка — общая и с разбивкой по модели и по виду детектора (модель или
эвристика). Это инструментация для полевой проверки; сама по себе она не
измеряет точность модели: оператор видит результат модели (см. docs/CV.md).
"""
from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any

from .models import CountingCorrection, CountingSession, HeadcountReconciliation

PENDING = "pending"


def _outcome(s: CountingSession) -> str:
    if s.review_outcome:
        return s.review_outcome
    return PENDING


def session_review_rows(tenant, since: datetime | None = None) -> list[dict[str, Any]]:
    """Строка на каждую сессию, переданную на проверку."""
    qs = (
        CountingSession.objects.filter(tenant=tenant, review_requested_at__isnull=False)
        .select_related("model_version", "reviewer", "target_group")
        .order_by("review_requested_at")
    )
    if since is not None:
        qs = qs.filter(review_requested_at__gte=since)
    sessions = list(qs)
    ids = [s.id for s in sessions]
    reasons: dict[Any, list[str]] = defaultdict(list)
    for sid, reason in (CountingCorrection.objects.filter(session_id__in=ids)
                        .exclude(reason=CountingCorrection.Reason.CONFIRMED)
                        .order_by("created_at").values_list("session_id", "reason")):
        reasons[sid].append(reason)
    recons = {r.session_id: r for r in HeadcountReconciliation.objects.filter(session_id__in=ids)}

    rows = []
    for s in sessions:
        requested = s.review_requested_at
        assert requested is not None  # отобраны по review_requested_at__isnull=False
        wait = (s.reviewed_at - requested).total_seconds() if s.reviewed_at else None
        correction = None
        if s.is_confirmed:
            correction = abs((s.confirmed_count_in or 0) - s.raw_count_in) + abs(
                (s.confirmed_count_out or 0) - s.raw_count_out)
        recon = recons.get(s.id)
        rows.append({
            "session": str(s.id),
            "requested_at": requested.isoformat(),
            "reviewed_at": s.reviewed_at.isoformat() if s.reviewed_at else "",
            "model": f"{s.model_version.name} {s.model_version.version}" if s.model_version else "",
            "detector_kind": s.detector_kind or "",
            "outcome": _outcome(s),
            "wait_seconds": wait,
            "raw_in": s.raw_count_in,
            "raw_out": s.raw_count_out,
            "final_in": s.confirmed_count_in,
            "final_out": s.confirmed_count_out,
            "correction_abs": correction,
            "reasons": reasons.get(s.id, []),
            "reviewer_is_operator": bool(s.reviewer_id and s.reviewer_id == s.operator_id),
            "reconciliation": recon.status if recon else "",
            "discrepancy": recon.discrepancy if recon else None,
        })
    return rows


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    outcomes = Counter(r["outcome"] for r in rows)
    decided = [r for r in rows if r["outcome"] != PENDING]
    waits = [r["wait_seconds"] for r in decided if r["wait_seconds"] is not None]
    corrections = [r["correction_abs"] for r in rows if r["correction_abs"] is not None]
    with_recon = [r for r in rows if r["reconciliation"]]

    def share(n: int, total: int) -> float | None:
        return n / total if total else None

    return {
        "n_sessions": len(rows),
        "n_decided": len(decided),
        "outcomes": dict(outcomes),
        "share_confirmed_unchanged": share(outcomes.get(CountingSession.ReviewOutcome.CONFIRMED_UNCHANGED, 0),
                                           len(decided)),
        "share_corrected": share(outcomes.get(CountingSession.ReviewOutcome.CORRECTED, 0), len(decided)),
        "share_rejected": share(outcomes.get(CountingSession.ReviewOutcome.REJECTED, 0), len(decided)),
        "wait_median_s": statistics.median(waits) if waits else None,
        "wait_p90_s": _percentile(waits, 0.9),
        "wait_median_h": statistics.median(waits) / 3600 if waits else None,
        "wait_p90_h": (_percentile(waits, 0.9) or 0.0) / 3600 if waits else None,
        "correction_mean_abs": (sum(corrections) / len(corrections)) if corrections else None,
        "reasons": dict(Counter(reason for r in rows for reason in r["reasons"])),
        "n_reconciled": len(with_recon),
        "share_discrepancy": share(sum(1 for r in with_recon if r["discrepancy"]), len(with_recon)),
        "self_reviewed": sum(1 for r in decided if r["reviewer_is_operator"]),
    }


def review_quality(tenant, since: datetime | None = None) -> dict[str, Any]:
    rows = session_review_rows(tenant, since)
    groups: dict[str, dict[str, list]] = {"model": defaultdict(list), "detector_kind": defaultdict(list)}
    for r in rows:
        groups["model"][r["model"] or "—"].append(r)
        groups["detector_kind"][r["detector_kind"] or "—"].append(r)
    return {
        "overall": summarize(rows),
        "by_model": {k: summarize(v) for k, v in sorted(groups["model"].items())},
        "by_detector_kind": {k: summarize(v) for k, v in sorted(groups["detector_kind"].items())},
        "rows": rows,
    }


CSV_FIELDS = ("session", "requested_at", "reviewed_at", "model", "detector_kind", "outcome", "wait_seconds",
              "raw_in", "raw_out", "final_in", "final_out", "correction_abs", "reasons", "reviewer_is_operator",
              "reconciliation", "discrepancy")
