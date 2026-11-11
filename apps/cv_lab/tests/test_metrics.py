"""Юнит-тесты detection/technical/behavioral метрик.

Не зависят от моделей и БД — чистые numpy/torchmetrics/sklearn вычисления
проверяются на известных случаях.
"""
from __future__ import annotations

import numpy as np
import pytest

from apps.cv_lab.metrics.behavioral import compute_behavioral_metrics
from apps.cv_lab.metrics.detection import (
    _box_iou,
    compute_detection_metrics,
    compute_pr_curve,
    match_predictions_to_ground_truth,
)
from apps.cv_lab.metrics.technical import compute_technical_metrics


class TestBoxIoU:
    def test_identical_boxes_iou_1(self):
        a = np.array([[0, 0, 10, 10]], dtype=np.float32)
        b = np.array([[0, 0, 10, 10]], dtype=np.float32)
        iou = _box_iou(a, b)
        assert iou[0, 0] == pytest.approx(1.0, abs=1e-5)

    def test_disjoint_boxes_iou_0(self):
        a = np.array([[0, 0, 10, 10]], dtype=np.float32)
        b = np.array([[20, 20, 30, 30]], dtype=np.float32)
        iou = _box_iou(a, b)
        assert iou[0, 0] == 0.0

    def test_half_overlap_iou(self):
        # Overlap 50% по площади
        a = np.array([[0, 0, 10, 10]], dtype=np.float32)  # 100
        b = np.array([[5, 0, 15, 10]], dtype=np.float32)  # 100; intersect 50
        iou = _box_iou(a, b)
        # intersection=50, union=150 → 0.333
        assert iou[0, 0] == pytest.approx(50.0 / 150.0, abs=1e-4)


class TestMatching:
    def test_perfect_match(self):
        preds = {
            0: [
                {"bbox_json": {"abs": [0, 0, 10, 10]}, "score": 0.9, "class_id": 0},
            ]
        }
        gts = {
            0: [
                {"bbox_json": {"abs": [0, 0, 10, 10]}, "class_id": 0},
            ]
        }
        result = match_predictions_to_ground_truth(preds, gts, iou_threshold=0.5)
        assert result["matches"].tolist() == [1]
        assert result["total_gt"] == 1

    def test_class_mismatch_is_fp(self):
        preds = {
            0: [
                {"bbox_json": {"abs": [0, 0, 10, 10]}, "score": 0.9, "class_id": 1},
            ]
        }
        gts = {
            0: [
                {"bbox_json": {"abs": [0, 0, 10, 10]}, "class_id": 0},
            ]
        }
        result = match_predictions_to_ground_truth(preds, gts, iou_threshold=0.5)
        # Класс не совпадает → не TP
        assert result["matches"].tolist() == [0]

    def test_low_iou_is_fp(self):
        preds = {0: [{"bbox_json": {"abs": [0, 0, 10, 10]}, "score": 0.9, "class_id": 0}]}
        gts = {0: [{"bbox_json": {"abs": [50, 50, 60, 60]}, "class_id": 0}]}
        result = match_predictions_to_ground_truth(preds, gts, iou_threshold=0.5)
        assert result["matches"].tolist() == [0]


class TestDetectionMetricsEnd2End:
    def test_perfect_detection_yields_p_r_1(self):
        preds = {
            0: [{"bbox_json": {"abs": [0, 0, 10, 10]}, "score": 0.95, "class_id": 0}],
            1: [{"bbox_json": {"abs": [5, 5, 15, 15]}, "score": 0.85, "class_id": 0}],
        }
        gts = {
            0: [{"bbox_json": {"abs": [0, 0, 10, 10]}, "class_id": 0}],
            1: [{"bbox_json": {"abs": [5, 5, 15, 15]}, "class_id": 0}],
        }
        classes = [{"id": 0, "name": "sheep"}]
        result = compute_detection_metrics(preds, gts, classes, iou_threshold=0.5)
        assert result["tp"] == 2
        assert result["fp"] == 0
        assert result["fn"] == 0
        assert result["precision"] == 1.0
        assert result["recall"] == 1.0
        assert result["f1"] == 1.0

    def test_half_missed_gives_recall_05(self):
        preds = {
            0: [{"bbox_json": {"abs": [0, 0, 10, 10]}, "score": 0.9, "class_id": 0}],
        }
        gts = {
            0: [
                {"bbox_json": {"abs": [0, 0, 10, 10]}, "class_id": 0},
                {"bbox_json": {"abs": [50, 50, 60, 60]}, "class_id": 0},
            ],
        }
        result = compute_detection_metrics(preds, gts, [{"id": 0, "name": "x"}])
        assert result["tp"] == 1
        assert result["fn"] == 1
        assert result["recall"] == 0.5

    def test_extra_predictions_lower_precision(self):
        preds = {
            0: [
                {"bbox_json": {"abs": [0, 0, 10, 10]}, "score": 0.9, "class_id": 0},
                {"bbox_json": {"abs": [50, 50, 60, 60]}, "score": 0.8, "class_id": 0},  # FP
            ],
        }
        gts = {0: [{"bbox_json": {"abs": [0, 0, 10, 10]}, "class_id": 0}]}
        result = compute_detection_metrics(preds, gts, [{"id": 0, "name": "x"}])
        assert result["tp"] == 1
        assert result["fp"] == 1
        assert result["precision"] == 0.5


class TestPRCurve:
    def test_pr_curve_monotone(self):
        scores = np.array([0.9, 0.8, 0.7, 0.6])
        matches = np.array([1, 1, 0, 1])  # 3 TP, 1 FP
        pr = compute_pr_curve(scores, matches, n_gt=3)
        assert pr["available"]
        assert max(pr["recall"]) == pytest.approx(1.0, abs=1e-3)
        assert pr["average_precision"] > 0.5


class TestTechnicalMetrics:
    def test_basic_aggregates(self):
        latencies = [10.0, 20.0, 30.0, 40.0, 50.0]
        cpu = [10.0, 12.0, 11.0]
        result = compute_technical_metrics(latencies, cpu_samples=cpu)
        assert result["available"]
        assert result["latency_ms"]["min"] == 10.0
        assert result["latency_ms"]["max"] == 50.0
        assert result["latency_ms"]["median"] == 30.0
        # FPS p50 = 1000/30 ≈ 33.3
        assert result["fps"]["p50"] == pytest.approx(1000 / 30, abs=0.1)
        assert "cpu_percent" in result["resources"]


class TestBehavioralMetrics:
    def test_empty_predictions(self):
        out = compute_behavioral_metrics([])
        assert not out["available"]

    def test_class_distribution(self):
        preds = [
            {"bbox_json": {"abs": [0, 0, 10, 10]}, "score": 0.5, "class_name": "sheep"},
            {"bbox_json": {"abs": [0, 0, 10, 10]}, "score": 0.7, "class_name": "sheep"},
            {"bbox_json": {"abs": [0, 0, 10, 10]}, "score": 0.3, "class_name": "dog"},
        ]
        out = compute_behavioral_metrics(preds)
        assert out["available"]
        assert out["class_distribution"]["sheep"] == 2
        assert out["class_distribution"]["dog"] == 1
        assert "confidence_histogram" in out
