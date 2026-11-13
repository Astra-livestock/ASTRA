"""
Краевые случаи метрик лаборатории: нет pycocotools, ROC при одном классе,
IoU через supervision, R² недоступен, пустые замеры задержки.
"""
import sys
from types import ModuleType
from unittest import mock

import numpy as np

from apps.cv_lab.metrics import counting, detection
from apps.cv_lab.metrics.technical import compute_latency_stats

BOX = np.array([[0, 0, 10, 10]], dtype=np.float32)


def test_map_without_pycocotools():
    with mock.patch.dict(sys.modules, {"pycocotools.coco": None}):
        out = detection.compute_map_pycocotools([], [])
    assert out["available"] is False and out["backend"] == "none"


def test_roc_with_single_class():
    out = detection.compute_roc_curve(np.array([0.9]), np.array([True]), n_gt=1)
    assert out["available"] is False


def test_iou_via_supervision():
    sv_utils = ModuleType("supervision.detection.utils")
    sv_utils.box_iou_batch = lambda a, b: np.ones((len(a), len(b)))
    with mock.patch.dict(sys.modules, {"supervision.detection.utils": sv_utils}):
        assert detection._box_iou(BOX, BOX).tolist() == [[1.0]]


def test_r2_failure_and_nan():
    per_video = [counting.evaluate_counting(pred_count_in=1, pred_count_out=0, gt_count_in=1, gt_count_out=0)]
    with mock.patch.object(counting, "r2_score", side_effect=ValueError("one sample"), create=True), \
            mock.patch("sklearn.metrics.r2_score", side_effect=ValueError("one sample")):
        out = counting.aggregate_counting_metrics(per_video)
    assert out["r2_total"] is None


def test_latency_empty():
    assert compute_latency_stats([]) == {"available": False}
