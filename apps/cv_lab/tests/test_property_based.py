"""Property-based tests через hypothesis.

Эти тесты ловят краевые случаи, которые ручной программист не предусмотрел:
- любые float bbox-координаты,
- любые размеры списков predictions/gts,
- IoU инварианты.
"""
from __future__ import annotations

import numpy as np
import pytest

try:
    from hypothesis import given, settings
    from hypothesis import strategies as st

    HYPOTHESIS_AVAILABLE = True
except ImportError:
    HYPOTHESIS_AVAILABLE = False

from apps.cv_lab.importers._common import normalize_bbox
from apps.cv_lab.metrics.counting import aggregate_counting_metrics, evaluate_counting
from apps.cv_lab.metrics.detection import _box_iou

pytestmark = pytest.mark.skipif(not HYPOTHESIS_AVAILABLE, reason="hypothesis not installed")


@given(
    x1=st.floats(min_value=0, max_value=100, allow_nan=False),
    y1=st.floats(min_value=0, max_value=100, allow_nan=False),
    dx=st.floats(min_value=1, max_value=100, allow_nan=False),
    dy=st.floats(min_value=1, max_value=100, allow_nan=False),
    w=st.integers(min_value=100, max_value=2000),
    h=st.integers(min_value=100, max_value=2000),
)
@settings(deadline=500)
def test_normalize_bbox_norm_in_unit_interval(x1, y1, dx, dy, w, h):
    """Любой bbox в пределах [0, w]×[0, h] → norm in [0, 1]."""
    x2 = min(x1 + dx, w)
    y2 = min(y1 + dy, h)
    res = normalize_bbox(x1, y1, x2, y2, w, h)
    assert res["abs"][0] <= res["abs"][2]
    assert res["abs"][1] <= res["abs"][3]
    if res["norm"] is not None:
        for v in res["norm"]:
            assert 0.0 <= v <= 1.0


@given(
    boxes_a=st.lists(
        st.tuples(
            st.floats(min_value=0, max_value=100, allow_nan=False),
            st.floats(min_value=0, max_value=100, allow_nan=False),
            st.floats(min_value=100, max_value=200, allow_nan=False),
            st.floats(min_value=100, max_value=200, allow_nan=False),
        ),
        min_size=0, max_size=5,
    ),
    boxes_b=st.lists(
        st.tuples(
            st.floats(min_value=0, max_value=100, allow_nan=False),
            st.floats(min_value=0, max_value=100, allow_nan=False),
            st.floats(min_value=100, max_value=200, allow_nan=False),
            st.floats(min_value=100, max_value=200, allow_nan=False),
        ),
        min_size=0, max_size=5,
    ),
)
@settings(deadline=1000)
def test_iou_in_unit_interval(boxes_a, boxes_b):
    """IoU всегда в [0, 1]."""
    a = np.array(boxes_a, dtype=np.float32) if boxes_a else np.zeros((0, 4), dtype=np.float32)
    b = np.array(boxes_b, dtype=np.float32) if boxes_b else np.zeros((0, 4), dtype=np.float32)
    iou = _box_iou(a, b)
    assert iou.shape == (len(boxes_a), len(boxes_b))
    if iou.size:
        assert iou.min() >= 0.0
        assert iou.max() <= 1.0 + 1e-5


@given(
    x1=st.floats(min_value=0, max_value=100, allow_nan=False),
    y1=st.floats(min_value=0, max_value=100, allow_nan=False),
)
@settings(deadline=500)
def test_iou_identity(x1, y1):
    """IoU(box, box) == 1.0 для любого валидного box."""
    box = np.array([[x1, y1, x1 + 10, y1 + 10]], dtype=np.float32)
    iou = _box_iou(box, box)
    assert iou[0, 0] == pytest.approx(1.0, abs=1e-3)


@given(
    a=st.tuples(
        st.floats(min_value=0, max_value=50, allow_nan=False),
        st.floats(min_value=0, max_value=50, allow_nan=False),
    ),
    b=st.tuples(
        st.floats(min_value=200, max_value=300, allow_nan=False),
        st.floats(min_value=200, max_value=300, allow_nan=False),
    ),
)
@settings(deadline=500)
def test_iou_disjoint_is_zero(a, b):
    """Непересекающиеся боксы → IoU = 0."""
    box_a = np.array([[a[0], a[1], a[0] + 10, a[1] + 10]], dtype=np.float32)
    box_b = np.array([[b[0], b[1], b[0] + 10, b[1] + 10]], dtype=np.float32)
    iou = _box_iou(box_a, box_b)
    assert iou[0, 0] == 0.0


@given(
    counts=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=1000),
            st.integers(min_value=0, max_value=1000),
            st.integers(min_value=0, max_value=1000),
            st.integers(min_value=0, max_value=1000),
        ),
        min_size=1, max_size=10,
    )
)
@settings(deadline=2000)
def test_counting_agg_idempotent(counts):
    """Агрегация одних и тех же данных дважды даёт те же скаляры."""
    records = [
        evaluate_counting(pred_count_in=p_in, pred_count_out=p_out, gt_count_in=g_in, gt_count_out=g_out)
        for p_in, p_out, g_in, g_out in counts
    ]
    agg1 = aggregate_counting_metrics(records)
    agg2 = aggregate_counting_metrics(records)
    if agg1["available"]:
        assert agg1["mae_total"] == agg2["mae_total"]
        assert agg1["rmse_total"] == agg2["rmse_total"]


@given(
    n=st.integers(min_value=0, max_value=10),
    m=st.integers(min_value=0, max_value=10),
)
@settings(deadline=500)
def test_pairwise_iou_shape(n, m):
    """_box_iou возвращает массив правильной формы (N, M)."""
    a = np.random.rand(n, 4).astype(np.float32) * 100
    b = np.random.rand(m, 4).astype(np.float32) * 100
    # Гарантируем x2>x1, y2>y1
    if n:
        a[:, 2:] += a[:, :2] + 1
    if m:
        b[:, 2:] += b[:, :2] + 1
    iou = _box_iou(a, b)
    assert iou.shape == (n, m)
