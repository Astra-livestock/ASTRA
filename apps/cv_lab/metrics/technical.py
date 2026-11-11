"""Технические метрики прогона: FPS, latency, CPU/RAM/GPU.

Через pandas — для агрегации перцентилей; psutil/pynvml — для системных ресурсов.
"""
from __future__ import annotations

from typing import Any

import numpy as np


def compute_latency_stats(latencies_ms: list[float]) -> dict[str, Any]:
    """avg/p50/p95/p99/min/max + FPS, гистограмма."""
    if not latencies_ms:
        return {"available": False}

    import pandas as pd

    arr = pd.Series(latencies_ms)
    fps_avg = 1000.0 / arr.mean() if arr.mean() > 0 else 0.0
    fps_p50 = 1000.0 / arr.median() if arr.median() > 0 else 0.0
    fps_p95 = 1000.0 / arr.quantile(0.95) if arr.quantile(0.95) > 0 else 0.0

    # Гистограмма для plotly
    counts, edges = np.histogram(arr, bins=20)

    return {
        "available": True,
        "latency_ms": {
            "avg": float(arr.mean()),
            "median": float(arr.median()),
            "p95": float(arr.quantile(0.95)),
            "p99": float(arr.quantile(0.99)),
            "min": float(arr.min()),
            "max": float(arr.max()),
        },
        "fps": {
            "avg": float(fps_avg),
            "p50": float(fps_p50),
            "p95": float(fps_p95),
        },
        "histogram": {
            "edges": edges.tolist(),
            "counts": counts.tolist(),
        },
        # Полный массив тайминга для plotly line-chart (frame_index vs latency).
        "timeline": arr.tolist(),
    }


def compute_resource_stats(cpu_samples: list[float], gpu_samples: list[float] | None = None,
                          ram_mb_samples: list[float] | None = None,
                          vram_mb_samples: list[float] | None = None) -> dict[str, Any]:
    """Агрегаты по CPU/GPU/RAM/VRAM."""
    out: dict[str, Any] = {}
    for name, samples in [
        ("cpu_percent", cpu_samples),
        ("gpu_percent", gpu_samples),
        ("ram_mb", ram_mb_samples),
        ("vram_mb", vram_mb_samples),
    ]:
        if not samples:
            continue
        arr = np.asarray(samples, dtype=np.float32)
        out[name] = {
            "avg": float(arr.mean()),
            "p95": float(np.quantile(arr, 0.95)),
            "max": float(arr.max()),
        }
    return out


def compute_technical_metrics(
    latencies_ms: list[float],
    cpu_samples: list[float] | None = None,
    gpu_samples: list[float] | None = None,
    ram_mb_samples: list[float] | None = None,
    vram_mb_samples: list[float] | None = None,
) -> dict[str, Any]:
    return {
        **compute_latency_stats(latencies_ms),
        "resources": compute_resource_stats(
            cpu_samples or [],
            gpu_samples or [],
            ram_mb_samples or [],
            vram_mb_samples or [],
        ),
    }
