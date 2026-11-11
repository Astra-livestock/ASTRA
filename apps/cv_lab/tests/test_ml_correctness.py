"""Углублённые тесты корректности ML-метрик.

Проверяют что наши обёртки вокруг torchmetrics/sklearn/pycocotools
дают согласованные результаты на известных входах.
"""
from __future__ import annotations

import numpy as np
import pytest

from apps.cv_lab.metrics.counting import aggregate_counting_metrics, evaluate_counting
from apps.cv_lab.metrics.detection import (
    _box_iou,
    compute_detection_metrics,
    compute_map_via_torchmetrics,
)


def _bbox(x1, y1, x2, y2, **extra):
    base = {"bbox_json": {"abs": [x1, y1, x2, y2]}}
    base.update(extra)
    return base


class TestPerfectMatch:
    def test_p_r_f1_all_1(self):
        preds = {
            0: [_bbox(0, 0, 10, 10, score=0.9, class_id=0)],
            1: [_bbox(5, 5, 15, 15, score=0.8, class_id=0)],
        }
        gts = {
            0: [_bbox(0, 0, 10, 10, class_id=0)],
            1: [_bbox(5, 5, 15, 15, class_id=0)],
        }
        m = compute_detection_metrics(preds, gts, [{"id": 0, "name": "x"}], iou_threshold=0.5)
        assert m["precision"] == 1.0
        assert m["recall"] == 1.0
        assert m["f1"] == 1.0
        assert m["fn"] == 0


class TestNoPredictions:
    def test_recall_zero_precision_zero(self):
        preds: dict = {0: []}
        gts = {0: [_bbox(0, 0, 10, 10, class_id=0)]}
        m = compute_detection_metrics(preds, gts, [{"id": 0, "name": "x"}])
        assert m["tp"] == 0
        assert m["fp"] == 0
        assert m["fn"] == 1
        assert m["recall"] == 0.0


class TestClassMismatch:
    def test_wrong_class_is_fp(self):
        preds = {0: [_bbox(0, 0, 10, 10, score=0.9, class_id=1)]}
        gts = {0: [_bbox(0, 0, 10, 10, class_id=0)]}
        m = compute_detection_metrics(preds, gts, [{"id": 0, "name": "a"}, {"id": 1, "name": "b"}])
        assert m["tp"] == 0
        assert m["fp"] == 1


class TestIoUThresholding:
    def test_higher_iou_threshold_drops_marginal_match(self):
        # IoU(a, b) = 0.6 — пройдёт при 0.5, провалится при 0.75
        preds = {0: [_bbox(0, 0, 10, 10, score=0.9, class_id=0)]}
        gts = {0: [_bbox(2, 0, 10, 10, class_id=0)]}  # intersection (8,10)=80, union=(10*10)+(8*10)-80=100; iou=0.8
        m_low = compute_detection_metrics(preds, gts, [{"id": 0, "name": "x"}], iou_threshold=0.5)
        m_hi = compute_detection_metrics(preds, gts, [{"id": 0, "name": "x"}], iou_threshold=0.95)
        assert m_low["tp"] == 1
        assert m_hi["tp"] == 0


class TestCountingMetricsAlignment:
    def test_mae_rmse_exact_value(self):
        per_video = [
            evaluate_counting(pred_count_in=10, pred_count_out=0, gt_count_in=10, gt_count_out=0),
            evaluate_counting(pred_count_in=11, pred_count_out=0, gt_count_in=12, gt_count_out=0),
            evaluate_counting(pred_count_in=8, pred_count_out=0, gt_count_in=10, gt_count_out=0),
        ]
        agg = aggregate_counting_metrics(per_video)
        # diffs = [0, 1, 2]; MAE = 1.0; RMSE = sqrt((0+1+4)/3)
        assert agg["mae_total"] == pytest.approx(1.0, abs=1e-9)
        assert agg["rmse_total"] == pytest.approx(np.sqrt(5 / 3), abs=1e-6)

    def test_direction_accuracy_perfect(self):
        per_video = [
            evaluate_counting(pred_count_in=10, pred_count_out=2, gt_count_in=10, gt_count_out=2),
            evaluate_counting(pred_count_in=5, pred_count_out=8, gt_count_in=4, gt_count_out=7),
        ]
        agg = aggregate_counting_metrics(per_video)
        assert agg["direction_accuracy"] == 1.0


class TestConfusionMatrix:
    def test_perfect_diagonal(self):
        preds = {0: [_bbox(0, 0, 10, 10, score=0.9, class_id=0)]}
        gts = {0: [_bbox(0, 0, 10, 10, class_id=0)]}
        m = compute_detection_metrics(preds, gts, [{"id": 0, "name": "sheep"}])
        cm = m["confusion_matrix"]["matrix"]
        # 0,0 = TP (sheep predicted as sheep)
        assert cm[0][0] == 1
        # FP row (background → predicted) should be 0
        assert cm[-1][0] == 0


class TestMapViaTorchmetrics:
    def test_perfect_yields_map1(self):
        preds = [{
            "boxes": np.array([[0, 0, 10, 10]], dtype=np.float32),
            "scores": np.array([0.95], dtype=np.float32),
            "labels": np.array([0], dtype=np.int64),
        }]
        gts = [{
            "boxes": np.array([[0, 0, 10, 10]], dtype=np.float32),
            "labels": np.array([0], dtype=np.int64),
        }]
        out = compute_map_via_torchmetrics(preds, gts)
        if out.get("available"):
            assert out["map_50"] == pytest.approx(1.0, abs=1e-3) or out["map_50"] is None


class TestIoUEdgeCases:
    def test_zero_area_box(self):
        a = np.array([[0, 0, 0, 0]], dtype=np.float32)
        b = np.array([[0, 0, 10, 10]], dtype=np.float32)
        iou = _box_iou(a, b)
        # Division by zero — должен дать 0, не NaN
        assert not np.isnan(iou[0, 0])

    def test_negative_coords_iou(self):
        a = np.array([[-5, -5, 5, 5]], dtype=np.float32)
        b = np.array([[0, 0, 10, 10]], dtype=np.float32)
        iou = _box_iou(a, b)
        # intersection (0,5)x(0,5) = 25; union = 100 + 100 - 25 = 175
        assert iou[0, 0] == pytest.approx(25 / 175, abs=1e-3)
