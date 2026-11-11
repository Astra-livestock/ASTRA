"""
mAP без PyTorch (основной образ) — эталонный COCOeval из pycocotools.

Значения сценариев посчитаны вручную по методике COCO (101 точка, IoU
0.50:0.05:0.95).
"""
import numpy as np
import pytest

from apps.cv_lab.metrics.detection import compute_map_pycocotools

pytest.importorskip("pycocotools")


def _p(boxes, scores, labels):
    return {"boxes": np.array(boxes, dtype=float).reshape(-1, 4), "scores": np.array(scores, dtype=float),
            "labels": np.array(labels)}


def _g(boxes, labels):
    return {"boxes": np.array(boxes, dtype=float).reshape(-1, 4), "labels": np.array(labels)}


def test_perfect_predictions_give_one():
    gts = [_g([[0, 0, 10, 10], [20, 20, 40, 40]], [0, 1])]
    res = compute_map_pycocotools([_p([[0, 0, 10, 10], [20, 20, 40, 40]], [0.9, 0.8], [0, 1])], gts)
    assert res["available"] and res["backend"] == "pycocotools"
    assert res["map_50"] == pytest.approx(1.0) and res["map_50_95"] == pytest.approx(1.0)
    assert res["mar_100"] == pytest.approx(1.0)
    assert {c["class_id"] for c in res["map_per_class"]} == {0, 1}


def test_false_positive_ranked_first_halves_precision():
    # FP (0.9) выше TP (0.8): при полноте 1 точность 1/2 → AP@0.5 = 0.5
    res = compute_map_pycocotools([_p([[50, 50, 60, 60], [0, 0, 10, 10]], [0.9, 0.8], [0, 0])],
                                  [_g([[0, 0, 10, 10]], [0])])
    assert res["map_50"] == pytest.approx(0.5, abs=1e-3)


def test_iou_threshold_sensitivity():
    # IoU = 64/100 → засчитывается при 0.50…0.60, не при 0.65…0.95 → mAP@[.5:.95] = 3/10
    res = compute_map_pycocotools([_p([[2, 2, 10, 10]], [0.9], [0])], [_g([[0, 0, 10, 10]], [0])])
    assert res["map_50"] == pytest.approx(1.0)
    assert res["map_75"] == pytest.approx(0.0)
    assert res["map_50_95"] == pytest.approx(0.3)


def test_missed_object_and_no_labels():
    res = compute_map_pycocotools([_p([], [], [])], [_g([[0, 0, 10, 10]], [0])])
    assert res["map_50"] == pytest.approx(0.0) and res["mar_100"] == pytest.approx(0.0)
    assert compute_map_pycocotools([_p([], [], [])], [_g([], [])])["available"] is False
