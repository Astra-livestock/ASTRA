"""
Property-based тесты ZoneEvaluator через hypothesis.

Инварианты, которые должны держаться при любых валидных входах:
  * point_in_polygon симметричен относительно сдвига (трансляции).
  * track_age < min_track_length → step никогда не эмитит.
  * После события — окно подавления `cd + min` всегда блокирует следующее.
  * Спустя окно подавления, при противоположном состоянии → ровно одно событие.
"""
from __future__ import annotations

import pytest

try:
    from hypothesis import HealthCheck, given, settings
    from hypothesis import strategies as st
    HYPOTHESIS_AVAILABLE = True
except ImportError:  # pragma: no cover
    HYPOTHESIS_AVAILABLE = False

from apps.cv.pipelines.counting import (
    TrackState,
    ZoneEvaluator,
    _point_in_polygon,
)

pytestmark = pytest.mark.skipif(
    not HYPOTHESIS_AVAILABLE, reason="hypothesis not installed"
)


def _make_track(track_id, x, y, history_len=10):
    bbox = (int(x - 5), int(y - 5), int(x + 5), int(y + 5))
    centroids = [(x, y)] * history_len
    return TrackState(
        track_id=track_id, bbox=bbox, score=0.9,
        last_seen_frame=history_len, centroid_history=centroids,
    )


SQUARE = [(0.0, 0.0), (100.0, 0.0), (100.0, 100.0), (0.0, 100.0)]


# ===========================================================================
# point_in_polygon — геометрические инварианты
# ===========================================================================
@settings(deadline=500, max_examples=50, suppress_health_check=[HealthCheck.too_slow])
@given(
    # Точки гарантированно внутри (10..90) или гарантированно снаружи (110..200)
    # с отступом от границы — ray-casting на границе не определён.
    px=st.one_of(
        st.floats(min_value=10.0, max_value=90.0, allow_nan=False, allow_infinity=False),
        st.floats(min_value=110.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    ),
    py=st.one_of(
        st.floats(min_value=10.0, max_value=90.0, allow_nan=False, allow_infinity=False),
        st.floats(min_value=110.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    ),
    # Сдвиг по целым числам, чтобы исключить float-precision на границе после shift.
    dx=st.integers(min_value=-50, max_value=50).map(float),
    dy=st.integers(min_value=-50, max_value=50).map(float),
)
def test_point_in_polygon_translation_invariant(px, py, dx, dy):
    """Сдвиг точки и полигона на один и тот же вектор → тот же результат.

    Исключаем точки на границе полигона (boundary в ray-casting undefined).
    """
    shifted_poly = [(x + dx, y + dy) for (x, y) in SQUARE]
    a = _point_in_polygon((px, py), SQUARE)
    b = _point_in_polygon((px + dx, py + dy), shifted_poly)
    assert a == b, f"translation broke invariant: ({px},{py})+({dx},{dy}): {a} != {b}"


@settings(deadline=500, max_examples=30)
@given(
    px=st.floats(min_value=200, max_value=10000, allow_nan=False, allow_infinity=False),
    py=st.floats(min_value=200, max_value=10000, allow_nan=False, allow_infinity=False),
)
def test_point_far_outside_polygon_always_false(px, py):
    """Точка с координатами далеко за SQUARE — гарантированно вне."""
    assert _point_in_polygon((px, py), SQUARE) is False


# ===========================================================================
# ZoneEvaluator: min_track_length блокирует эмиссию короткого трека
# ===========================================================================
@settings(deadline=500, max_examples=30)
@given(
    track_age=st.integers(min_value=1, max_value=4),
    min_required=st.integers(min_value=5, max_value=10),
)
def test_short_track_never_emits(track_age, min_required):
    """track_age < min_track_length → ze.step никогда не возвращает событие."""
    ze = ZoneEvaluator(
        {"polygon": SQUARE},
        min_track_length=min_required,
        cooldown_frames=1,
    )
    # Делаем переход «снаружи → внутрь» (потенциально событие 'in')
    # но короткий track_age должен блокировать
    t_out = _make_track("t1", 200, 200, history_len=track_age)
    ze.step(t_out, 0)
    t_in = _make_track("t1", 50, 50, history_len=track_age)
    result = ze.step(t_in, 1)
    assert result is None, f"emitted {result} for track_age={track_age} < min={min_required}"


# ===========================================================================
# ZoneEvaluator: окно подавления всегда блокирует
# ===========================================================================
@settings(deadline=500, max_examples=20)
@given(
    cd=st.integers(min_value=1, max_value=10),
    mn=st.integers(min_value=2, max_value=5),
    gap=st.integers(min_value=1, max_value=12),
)
def test_within_window_no_emit_after_event(cd, mn, gap):
    """После эмиссии события, в течение cd+mn кадров — ze.step должен быть None."""
    # event фиксируется только если gap <= cd+mn — иначе тест бессодержательный
    if gap > cd + mn:
        return
    ze = ZoneEvaluator(
        {"polygon": SQUARE},
        min_track_length=mn,
        cooldown_frames=cd,
    )
    # Кадр 0: снаружи (инициализация state)
    ze.step(_make_track("t1", 200, 200, history_len=max(mn, 2)), 0)
    # Кадр 1: внутрь — эмитим 'in'
    r1 = ze.step(_make_track("t1", 50, 50, history_len=max(mn + 1, 3)), 1)
    assert r1 == "in"
    # Кадр (1 + gap): наружу — должен быть None (окно подавления)
    r2 = ze.step(
        _make_track("t1", 200, 200, history_len=max(mn + 2, 4)),
        1 + gap,
    )
    assert r2 is None, f"emitted in cooldown window: cd={cd} mn={mn} gap={gap} → {r2}"


# ===========================================================================
# ZoneEvaluator: после окна подавления — событие эмитится
# ===========================================================================
@settings(deadline=500, max_examples=20)
@given(
    cd=st.integers(min_value=1, max_value=5),
    mn=st.integers(min_value=2, max_value=4),
)
def test_after_window_emits_reverse(cd, mn):
    """После cd+mn+1 кадров вне зоны — следующий step эмитит 'out'."""
    ze = ZoneEvaluator(
        {"polygon": SQUARE},
        min_track_length=mn,
        cooldown_frames=cd,
    )
    # Установка: снаружи → внутрь → 'in'
    ze.step(_make_track("t1", 200, 200, history_len=max(mn, 2)), 0)
    assert ze.step(_make_track("t1", 50, 50, history_len=max(mn + 1, 3)), 1) == "in"
    # Проходим окно подавления (cd+mn кадров без событий)
    for f in range(2, 2 + cd + mn):
        ze.step(_make_track("t1", 200, 200, history_len=max(mn + 2, 4)), f)
    # Кадр сразу за окном (2 + cd + mn): должен эмитнуть 'out'
    r = ze.step(
        _make_track("t1", 200, 200, history_len=max(mn + 2, 4)),
        2 + cd + mn,
    )
    assert r == "out", f"expected 'out' after window cd={cd} mn={mn}, got {r}"


# ===========================================================================
# ZoneEvaluator: gate без обеих линий не сконфигурирован
# ===========================================================================
@settings(deadline=500, max_examples=10)
@given(
    have_a=st.booleans(),
    have_b=st.booleans(),
)
def test_gate_requires_both_lines(have_a, have_b):
    """gate должен быть configured только если есть и line_a, и line_b."""
    cfg: dict = {"gate": {}}
    if have_a:
        cfg["gate"]["line_a"] = [[0, 0], [100, 0]]
    if have_b:
        cfg["gate"]["line_b"] = [[0, 100], [100, 100]]
    ze = ZoneEvaluator(cfg, min_track_length=2)
    assert ze.configured == (have_a and have_b)
