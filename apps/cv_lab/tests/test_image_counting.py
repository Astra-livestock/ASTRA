"""Подсчёт по кадрам: MAE/RMSE/смещение/MAPE, разбивка по тегам, парное сравнение."""
import math

import pytest

from apps.cv_lab.metrics.image_counting import compare_paired, evaluate_image_counts, summarize_counts


def test_summarize_empty():
    s = summarize_counts([])
    assert s["n_images"] == 0
    assert s["mae"] is None and s["rmse"] is None and s["mape"] is None


def test_summarize_basic_values():
    rows = [{"gt": 10, "pred": 8}, {"gt": 20, "pred": 25}, {"gt": 0, "pred": 1}]
    s = summarize_counts(rows)
    assert s["n_images"] == 3
    assert s["mae"] == pytest.approx((2 + 5 + 1) / 3)
    assert s["bias"] == pytest.approx((-2 + 5 + 1) / 3)
    assert s["rmse"] == pytest.approx(math.sqrt((4 + 25 + 1) / 3))
    # Кадр с M = 0 исключён из MAPE и посчитан отдельно.
    assert s["mape"] == pytest.approx((20.0 + 25.0) / 2)
    assert s["n_mape"] == 2 and s["n_zero_gt"] == 1
    assert s["gt_total"] == 30 and s["pred_total"] == 34


def test_summarize_all_zero_gt_has_no_mape():
    s = summarize_counts([{"gt": 0, "pred": 0}])
    assert s["mape"] is None and s["n_zero_gt"] == 1 and s["mae"] == 0


def test_evaluate_by_tag_and_per_image():
    rows = [
        {"image": "a", "gt": 10, "pred": 9, "tags": ["near"]},
        {"image": "b", "gt": 100, "pred": 60, "tags": ["dense", "distant"]},
        {"image": "c", "gt": 5, "pred": 5},
    ]
    r = evaluate_image_counts(rows)
    assert r["available"] is True
    assert set(r["by_tag"]) == {"near", "dense", "distant"}
    assert r["by_tag"]["dense"]["mae"] == 40
    assert r["by_tag"]["near"]["n_images"] == 1
    assert r["per_image"][1]["signed_error"] == -40
    assert r["per_image"][2]["tags"] == []
    assert r["overall"]["n_images"] == 3


def test_evaluate_empty():
    r = evaluate_image_counts([])
    assert r["available"] is False and r["by_tag"] == {} and r["overall"]["n_images"] == 0


def test_compare_paired():
    a = evaluate_image_counts([
        {"image": "1", "gt": 10, "pred": 5},
        {"image": "2", "gt": 10, "pred": 10},
        {"image": "3", "gt": 10, "pred": 9},
        {"image": "x", "gt": 1, "pred": 1},
    ])["per_image"]
    b = evaluate_image_counts([
        {"image": "1", "gt": 10, "pred": 9},
        {"image": "2", "gt": 10, "pred": 10},
        {"image": "3", "gt": 10, "pred": 6},
        {"image": "y", "gt": 1, "pred": 1},
    ])["per_image"]
    c = compare_paired(a, b)
    assert c["n_common"] == 3
    assert (c["b_better"], c["equal"], c["b_worse"]) == (1, 1, 1)
    assert c["mean_ae_difference"] == pytest.approx((-4 + 0 + 3) / 3)
    assert c["only_in_a"] == 1 and c["only_in_b"] == 1


def test_compare_paired_no_overlap():
    c = compare_paired([], [])
    assert c["n_common"] == 0 and c["mean_ae_difference"] is None
