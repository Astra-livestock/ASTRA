"""Юнит-тесты counting-метрик (этап 4)."""
from __future__ import annotations

import pytest

from apps.cv_lab.metrics.counting import (
    aggregate_counting_metrics,
    evaluate_counting,
)


class TestEvaluateCounting:
    def test_perfect_match(self):
        r = evaluate_counting(pred_count_in=10, pred_count_out=2, gt_count_in=10, gt_count_out=2)
        assert r["abs_err_in"] == 0
        assert r["abs_err_out"] == 0
        assert r["total_abs_err"] == 0
        assert r["relative_err"] == 0.0
        assert r["direction_correct"] is True

    def test_undercount(self):
        r = evaluate_counting(pred_count_in=8, pred_count_out=2, gt_count_in=12, gt_count_out=2)
        assert r["abs_err_in"] == 4
        assert r["abs_err_out"] == 0
        assert r["total_abs_err"] == 4
        assert abs(r["relative_err"] - 4 / 14) < 1e-6
        assert r["direction_correct"] is True  # оба положительные

    def test_direction_wrong(self):
        # GT: вошло больше (gt_net = +5), Pred: вышло больше (pred_net = -3)
        r = evaluate_counting(pred_count_in=2, pred_count_out=5, gt_count_in=8, gt_count_out=3)
        assert r["direction_correct"] is False


class TestAggregateMetrics:
    def test_empty(self):
        assert aggregate_counting_metrics([]) == {"available": False, "reason": "empty"}

    def test_mae_rmse_r2(self):
        per_video = [
            evaluate_counting(pred_count_in=10, pred_count_out=0, gt_count_in=10, gt_count_out=0),
            evaluate_counting(pred_count_in=11, pred_count_out=0, gt_count_in=12, gt_count_out=0),
            evaluate_counting(pred_count_in=8, pred_count_out=0, gt_count_in=10, gt_count_out=0),
        ]
        agg = aggregate_counting_metrics(per_video)
        assert agg["available"]
        # totals: pred=[10,11,8], gt=[10,12,10] → diffs=[0,1,2] → MAE = (0+1+2)/3 = 1.0
        assert agg["mae_total"] == pytest.approx(1.0, abs=1e-6)
        # RMSE = sqrt((0+1+4)/3) = sqrt(5/3) ≈ 1.291
        assert agg["rmse_total"] == pytest.approx(1.2909944, abs=1e-3)
        assert agg["direction_accuracy"] == 1.0
        assert len(agg["per_video"]) == 3
        assert "scatter" in agg
        assert "error_bar" in agg

    def test_mixed_directions(self):
        per_video = [
            evaluate_counting(pred_count_in=10, pred_count_out=5, gt_count_in=10, gt_count_out=5),  # correct
            evaluate_counting(pred_count_in=5, pred_count_out=10, gt_count_in=10, gt_count_out=5),  # wrong
        ]
        agg = aggregate_counting_metrics(per_video)
        assert agg["direction_accuracy"] == 0.5
