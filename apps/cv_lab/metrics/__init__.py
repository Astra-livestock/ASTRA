"""Метрики качества и производительности модели для LabRun.

Архитектура:
  detection.py — Precision/Recall/F1, mAP, PR-curve, ROC, confusion matrix
                 через torchmetrics + sklearn + pycocotools.
  counting.py  — MAE/RMSE/R²/direction accuracy через sklearn (этап 4).
  technical.py — FPS, latency p50/p95/p99 через pandas; CPU/GPU через psutil/pynvml.
  behavioral.py — гистограмма confidence, bbox-size distribution.
"""
from .behavioral import compute_behavioral_metrics
from .counting import aggregate_counting_metrics, evaluate_counting
from .detection import compute_detection_metrics
from .technical import compute_technical_metrics

__all__ = [
    "compute_detection_metrics",
    "compute_technical_metrics",
    "compute_behavioral_metrics",
    "evaluate_counting",
    "aggregate_counting_metrics",
]
