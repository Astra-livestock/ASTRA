"""Подсчёт по кадрам: сколько животных модель насчитала на изображении против эталона.

Единица наблюдения — кадр. Для каждого кадра:
    AE = |P − M|, signed = P − M, где P — число рамок модели (после порога и
    фильтра классов), M — эталонное число животных (число рамок разметки или
    явный подсчёт кадра).

Агрегаты: MAE, RMSE, смещение (среднее P − M), MAPE (только по кадрам с M > 0;
число исключённых кадров с M = 0 возвращается отдельно), разбивка по тегам
кадра (например near / dense / distant) и парное сравнение двух моделей на
одних и тех же кадрах.
"""
from __future__ import annotations

import math
from typing import Any


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def summarize_counts(rows: list[dict]) -> dict[str, Any]:
    """Агрегаты по списку кадров [{"gt": M, "pred": P, ...}, ...]."""
    if not rows:
        return {"n_images": 0, "mae": None, "rmse": None, "bias": None, "mape": None,
                "n_mape": 0, "n_zero_gt": 0, "gt_total": 0, "pred_total": 0}
    signed = [float(r["pred"]) - float(r["gt"]) for r in rows]
    abs_err = [abs(s) for s in signed]
    with_gt = [r for r in rows if r["gt"] > 0]
    ape = [abs(float(r["pred"]) - float(r["gt"])) / float(r["gt"]) * 100.0 for r in with_gt]
    pred_total = int(sum(r["pred"] for r in rows))
    summary: dict[str, Any] = {
        "n_images": len(rows),
        "mae": _mean(abs_err),
        "rmse": math.sqrt(_mean([s * s for s in signed]) or 0.0),
        "bias": _mean(signed),
        "mape": _mean(ape),
        "n_mape": len(with_gt),
        "n_zero_gt": len(rows) - len(with_gt),
        "gt_total": int(sum(r["gt"] for r in rows)),
        "pred_total": pred_total,
    }
    if all("weak" in r for r in rows):
        # Доля слабых кандидатов (ниже рабочего порога) среди всех кандидатов —
        # тот же признак возможного недосчёта, что у сессии подсчёта.
        weak = int(sum(r["weak"] for r in rows))
        total = weak + pred_total
        summary.update({
            "weak_total": weak,
            "weak_share": weak / total if total else None,
            "n_no_candidates": sum(1 for r in rows if not r["pred"] and not r["weak"]),
        })
    return summary


def evaluate_image_counts(rows: list[dict]) -> dict[str, Any]:
    """Подсчёт по кадрам с разбивкой по тегам.

    rows: [{"image": id, "gt": M, "pred": P, "tags": [..]}, ...]
    Кадр с несколькими тегами входит в каждую группу.
    """
    per_image: list[dict[str, Any]] = []
    for r in rows:
        signed = int(r["pred"]) - int(r["gt"])
        row = {
            "image": str(r["image"]),
            "tags": list(r.get("tags") or []),
            "gt": int(r["gt"]),
            "pred": int(r["pred"]),
            "signed_error": signed,
            "abs_error": abs(signed),
        }
        if "weak" in r:
            row["weak"] = int(r["weak"])
        per_image.append(row)
    tags = sorted({t for r in per_image for t in r["tags"]})
    by_tag = {t: summarize_counts([r for r in per_image if t in r["tags"]]) for t in tags}
    return {"available": bool(per_image), "overall": summarize_counts(per_image),
            "by_tag": by_tag, "per_image": per_image}


def compare_paired(per_image_a: list[dict], per_image_b: list[dict]) -> dict[str, Any]:
    """Парное сравнение двух прогонов на общих кадрах: у кого меньше AE и на скольких кадрах."""
    a = {r["image"]: r for r in per_image_a}
    b = {r["image"]: r for r in per_image_b}
    common = sorted(set(a) & set(b))
    better = sum(1 for k in common if b[k]["abs_error"] < a[k]["abs_error"])
    worse = sum(1 for k in common if b[k]["abs_error"] > a[k]["abs_error"])
    diff = [b[k]["abs_error"] - a[k]["abs_error"] for k in common]
    return {
        "n_common": len(common),
        "b_better": better,
        "equal": len(common) - better - worse,
        "b_worse": worse,
        "mean_ae_difference": _mean([float(d) for d in diff]),
        "only_in_a": len(set(a) - set(b)),
        "only_in_b": len(set(b) - set(a)),
    }
