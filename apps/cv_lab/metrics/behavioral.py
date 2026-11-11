"""Поведенческие метрики: гистограмма confidence, размеры bbox.

Используется для оценки модели в отсутствии ground truth (как proxy качества).
"""
from __future__ import annotations

from typing import Any

import numpy as np


def compute_behavioral_metrics(
    predictions: list[dict],
) -> dict[str, Any]:
    """predictions: [{bbox_json, score, class_id, class_name}, ...]"""
    if not predictions:
        return {
            "available": False,
            "reason": "no predictions",
        }

    scores = np.array([float(p.get("score", 0.0)) for p in predictions], dtype=np.float32)

    # bbox sizes (sqrt of area)
    sizes: list[float] = []
    aspect_ratios: list[float] = []
    for p in predictions:
        bbox = (p.get("bbox_json") or {}).get("abs") or [0, 0, 0, 0]
        x1, y1, x2, y2 = bbox[:4]
        w = max(0.0, float(x2) - float(x1))
        h = max(0.0, float(y2) - float(y1))
        sizes.append(float(np.sqrt(w * h)))
        aspect_ratios.append(float(w / h) if h > 0 else 0.0)

    sizes_arr = np.array(sizes, dtype=np.float32)
    ratios_arr = np.array(aspect_ratios, dtype=np.float32)

    # Гистограммы
    conf_counts, conf_edges = np.histogram(scores, bins=20, range=(0.0, 1.0))
    size_counts, size_edges = np.histogram(sizes_arr, bins=20)
    ratio_counts, ratio_edges = np.histogram(ratios_arr, bins=20, range=(0.0, 5.0))

    # Class distribution
    class_counts: dict[str, int] = {}
    for p in predictions:
        cname = p.get("class_name") or f"class_{p.get('class_id', 0)}"
        class_counts[cname] = class_counts.get(cname, 0) + 1

    return {
        "available": True,
        "n_predictions": len(predictions),
        "confidence_avg": float(scores.mean()),
        "confidence_median": float(np.median(scores)),
        "confidence_histogram": {
            "edges": conf_edges.tolist(),
            "counts": conf_counts.tolist(),
        },
        "bbox_size_histogram": {
            "edges": size_edges.tolist(),
            "counts": size_counts.tolist(),
            "avg_size": float(sizes_arr.mean()),
        },
        "aspect_ratio_histogram": {
            "edges": ratio_edges.tolist(),
            "counts": ratio_counts.tolist(),
        },
        "class_distribution": class_counts,
    }
