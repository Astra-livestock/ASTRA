"""Метрики с NaN/inf сохраняются (PostgreSQL JSON их не принимает)."""
import math

from apps.cv_lab.models import finite_json


def test_finite_json_replaces_non_finite_recursively():
    data = {"roc": {"fpr": [float("nan"), 0.5, float("inf")]}, "auc": -math.inf, "n": 3, "name": "x"}
    assert finite_json(data) == {"roc": {"fpr": [None, 0.5, None]}, "auc": None, "n": 3, "name": "x"}
