"""Метрики подсчёта (counting): MAE, RMSE, R², direction accuracy.

Используется когда LabRun.kind=offline_video и доступен LabCountingGT.
Эталон может быть:
  - явный (LabCountingGT из CSV),
  - proxy от оператора (corrected count из CountingSession.corrections).
"""
from __future__ import annotations

from typing import Any

import numpy as np


def evaluate_counting(
    *,
    pred_count_in: int,
    pred_count_out: int,
    gt_count_in: int,
    gt_count_out: int,
) -> dict[str, Any]:
    """Метрики для одного видео.

    Возвращает абсолютную ошибку по in/out, направленность, относительную ошибку.
    """
    abs_err_in = abs(pred_count_in - gt_count_in)
    abs_err_out = abs(pred_count_out - gt_count_out)
    total_gt = gt_count_in + gt_count_out
    total_pred = pred_count_in + pred_count_out
    total_abs_err = abs(total_pred - total_gt)
    rel_err = (total_abs_err / total_gt) if total_gt > 0 else None

    # direction_correct = 1 если предсказание ушло в ту же сторону, что и GT
    pred_net = pred_count_in - pred_count_out
    gt_net = gt_count_in - gt_count_out
    direction_correct = int(np.sign(pred_net) == np.sign(gt_net))

    return {
        "pred_count_in": pred_count_in,
        "pred_count_out": pred_count_out,
        "gt_count_in": gt_count_in,
        "gt_count_out": gt_count_out,
        "abs_err_in": abs_err_in,
        "abs_err_out": abs_err_out,
        "total_abs_err": total_abs_err,
        "relative_err": rel_err,
        "direction_correct": bool(direction_correct),
    }


def aggregate_counting_metrics(per_video: list[dict]) -> dict[str, Any]:
    """Агрегаты по нескольким видео: MAE, RMSE, R² через sklearn.

    per_video: [{pred_count_in, gt_count_in, pred_count_out, gt_count_out, ...}, ...]
    """
    if not per_video:
        return {"available": False, "reason": "empty"}

    from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

    # Total counts (in + out)
    pred_totals = np.array([p["pred_count_in"] + p["pred_count_out"] for p in per_video], dtype=np.float64)
    gt_totals = np.array([p["gt_count_in"] + p["gt_count_out"] for p in per_video], dtype=np.float64)

    pred_ins = np.array([p["pred_count_in"] for p in per_video], dtype=np.float64)
    gt_ins = np.array([p["gt_count_in"] for p in per_video], dtype=np.float64)
    pred_outs = np.array([p["pred_count_out"] for p in per_video], dtype=np.float64)
    gt_outs = np.array([p["gt_count_out"] for p in per_video], dtype=np.float64)

    def _safe_float(x):
        """Заменить NaN/Inf на None — иначе JSONField падает с 'Token NaN invalid'.
        Postgres JSON не принимает NaN/Inf (это не валидный JSON по RFC 7159).
        """
        try:
            v = float(x)
        except (TypeError, ValueError):
            return None
        if np.isnan(v) or np.isinf(v):
            return None
        return v

    mae_total = _safe_float(mean_absolute_error(gt_totals, pred_totals))
    rmse_total = _safe_float(np.sqrt(mean_squared_error(gt_totals, pred_totals)))
    try:
        r2_total = _safe_float(r2_score(gt_totals, pred_totals))
    except Exception:  # noqa: BLE001
        r2_total = None

    direction_acc = float(np.mean([int(p["direction_correct"]) for p in per_video]))

    return {
        "available": True,
        "n_videos": len(per_video),
        "mae_total": mae_total,
        "rmse_total": rmse_total,
        "r2_total": r2_total,
        "mae_in": _safe_float(mean_absolute_error(gt_ins, pred_ins)),
        "mae_out": _safe_float(mean_absolute_error(gt_outs, pred_outs)),
        "direction_accuracy": _safe_float(direction_acc),
        "per_video": per_video,
        # Данные для plotly scatter (predicted vs gt) и bar (error per video)
        "scatter": {
            "gt": gt_totals.tolist(),
            "pred": pred_totals.tolist(),
        },
        "error_bar": {
            "labels": [f"video_{i}" for i in range(len(per_video))],
            "errors": (pred_totals - gt_totals).tolist(),
        },
    }
