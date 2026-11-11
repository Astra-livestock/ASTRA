"""
ML correctness — «золотые» сценарии ZoneEvaluator для polygon/line/gate.

Закрепляет ожидаемую семантику после фикса:
  * cooldown = cooldown_frames «глухоты» + min_track_length стабильности.
  * last_inside (polygon) сохраняется во время окна подавления —
    обратный переход счётчик не «съедается» в cooldown.

Каждый тест — отдельный сценарий с явной трассой step()-вызовов.
"""
from __future__ import annotations

from apps.cv.pipelines.counting import (
    TrackState,
    ZoneEvaluator,
    _point_in_polygon,
)


def _make_track(track_id, x, y, history_len=10):
    bbox = (int(x - 5), int(y - 5), int(x + 5), int(y + 5))
    centroids = [(x, y)] * history_len
    return TrackState(
        track_id=track_id, bbox=bbox, score=0.9,
        last_seen_frame=history_len, centroid_history=centroids,
    )


SQUARE = {"polygon": [[0, 0], [100, 0], [100, 100], [0, 100]]}


# ===========================================================================
# Polygon: «золотые» сценарии
# ===========================================================================
class TestPolygonGoldenScenarios:
    def test_in_only_emits_single_in(self):
        """Трек заходит и остаётся внутри → ровно одно 'in'."""
        ze = ZoneEvaluator(SQUARE, min_track_length=2, cooldown_frames=1)
        t0 = _make_track("t1", 200, 200, history_len=2)
        assert ze.step(t0, 0) is None
        t1 = _make_track("t1", 50, 50, history_len=3)
        assert ze.step(t1, 1) == "in"
        # Продолжаем находиться внутри
        for f in range(2, 30):
            assert ze.step(_make_track("t1", 50, 50, history_len=f + 2), f) is None

    def test_out_only_no_events(self):
        """Трек всегда снаружи → 0 событий."""
        ze = ZoneEvaluator(SQUARE, min_track_length=2, cooldown_frames=1)
        for f in range(10):
            t = _make_track("t1", 200, 200, history_len=f + 2)
            assert ze.step(t, f) is None

    def test_inside_only_with_short_track_blocked(self):
        """Трек внутри, но history_len < min_track_length → нет 'in'."""
        ze = ZoneEvaluator(SQUARE, min_track_length=5, cooldown_frames=1)
        t = _make_track("t1", 50, 50, history_len=1)
        assert ze.step(t, 0) is None
        t = _make_track("t1", 50, 50, history_len=2)
        assert ze.step(t, 1) is None  # 2 < 5

    def test_in_out_in_within_window_single_event(self):
        """Дрожание (in/out/in) внутри окна подавления → только 1 событие 'in'."""
        ze = ZoneEvaluator(SQUARE, min_track_length=2, cooldown_frames=5)
        assert ze.step(_make_track("t1", 200, 200, history_len=2), 0) is None
        # Заходим
        assert ze.step(_make_track("t1", 50, 50, history_len=3), 1) == "in"
        # Внутри окна подавления = cooldown(5)+min(2)=7: эмиссии быть не должно
        for f in range(2, 8):
            r = ze.step(_make_track("t1", 200 if f % 2 == 0 else 50, 200 if f % 2 == 0 else 50, history_len=f + 2), f)
            assert r is None, f"unexpected emit at frame {f}: {r}"

    def test_in_then_out_outside_window_two_events(self):
        """Заход + долгое отсутствие → 'in' и 'out' эмитятся."""
        ze = ZoneEvaluator(SQUARE, min_track_length=2, cooldown_frames=1)
        assert ze.step(_make_track("t1", 200, 200, history_len=2), 0) is None
        assert ze.step(_make_track("t1", 50, 50, history_len=3), 1) == "in"
        # Снаружи окна подавления (1+2=3) — кадр 5+ свободен
        # Прогоняем 2-4 в окне — None, затем 6 — должен эмитнуть 'out'
        for f in range(2, 5):
            r = ze.step(_make_track("t1", 200, 200, history_len=f + 2), f)
            assert r is None
        assert ze.step(_make_track("t1", 200, 200, history_len=8), 6) == "out"

    def test_direction_mode_out_of_pen_flips_labels(self):
        """direction_mode='out_of_pen' меняет 'in' и 'out' местами."""
        ze = ZoneEvaluator(
            SQUARE, min_track_length=2, cooldown_frames=1,
            direction_mode="out_of_pen",
        )
        ze.step(_make_track("t1", 200, 200, history_len=2), 0)
        # Заходим в зону → при out_of_pen это 'out'
        assert ze.step(_make_track("t1", 50, 50, history_len=3), 1) == "out"
        for f in range(2, 5):
            ze.step(_make_track("t1", 200, 200, history_len=f + 2), f)
        # Выходим → 'in' при out_of_pen
        assert ze.step(_make_track("t1", 200, 200, history_len=8), 6) == "in"

    def test_independent_state_per_track_id(self):
        """t1 и t2 — независимые состояния; cooldown одного не блокирует другой."""
        ze = ZoneEvaluator(SQUARE, min_track_length=2, cooldown_frames=1)
        # t1 заходит
        ze.step(_make_track("t1", 200, 200, history_len=2), 0)
        assert ze.step(_make_track("t1", 50, 50, history_len=3), 1) == "in"
        # t2 заходит на том же кадре — должен также эмитнуть 'in'
        ze.step(_make_track("t2", 200, 200, history_len=2), 0)
        assert ze.step(_make_track("t2", 50, 50, history_len=3), 1) == "in"


# ===========================================================================
# Polygon: degenerate inputs
# ===========================================================================
class TestPolygonDegenerate:
    def test_polygon_lt3_vertices_not_configured(self):
        """Полигон с < 3 точек → ze не сконфигурирован."""
        ze = ZoneEvaluator({"polygon": [[0, 0], [1, 1]]}, min_track_length=2)
        assert not ze.configured
        # step должен молча возвращать None
        assert ze.step(_make_track("t1", 50, 50, history_len=2), 0) is None

    def test_polygon_concave_l_shape(self):
        """L-образный полигон: проверка _point_in_polygon на вогнутость."""
        l_shape = [(0, 0), (10, 0), (10, 5), (5, 5), (5, 10), (0, 10)]
        assert _point_in_polygon((2, 2), l_shape)
        assert not _point_in_polygon((7, 7), l_shape)

    def test_polygon_with_self_intersection(self):
        """Bowtie-полигон (self-intersection) — алгоритм должен дать стабильный ответ."""
        bowtie = [(0, 0), (10, 10), (10, 0), (0, 10)]
        # Любой результат True/False приемлем; главное — не падает и не зацикливается
        assert isinstance(_point_in_polygon((5, 5), bowtie), bool)


# ===========================================================================
# Line: семантика не должна сломаться от polygon-фикса
# ===========================================================================
class TestLineSemanticsPreserved:
    def test_line_crossing_emits_first_event(self):
        """Первый кросс линии — событие эмитится."""
        ze = ZoneEvaluator(
            {"line": [[0, 50], [100, 50]]},
            min_track_length=2, cooldown_frames=1,
        )
        ze.step(_make_track("t1", 50, 10, history_len=2), 0)
        r = ze.step(_make_track("t1", 50, 90, history_len=3), 1)
        assert r in ("in", "out")

    def test_line_high_cooldown_blocks_double(self):
        """cooldown=20 блокирует второй кросс на следующем кадре."""
        ze = ZoneEvaluator(
            {"line": [[0, 50], [100, 50]]},
            min_track_length=2, cooldown_frames=20,
        )
        ze.step(_make_track("t1", 50, 10, history_len=2), 0)
        assert ze.step(_make_track("t1", 50, 90, history_len=3), 1) is not None
        # Туда-обратно внутри окна
        assert ze.step(_make_track("t1", 50, 10, history_len=4), 2) is None
        assert ze.step(_make_track("t1", 50, 90, history_len=5), 3) is None

    def test_line_track_too_short_no_event(self):
        ze = ZoneEvaluator(
            {"line": [[0, 50], [100, 50]]},
            min_track_length=5, cooldown_frames=1,
        )
        ze.step(_make_track("t1", 50, 10, history_len=1), 0)
        assert ze.step(_make_track("t1", 50, 90, history_len=2), 1) is None


# ===========================================================================
# Gate (две линии): in только при пересечении обеих
# ===========================================================================
class TestGateSemantics:
    def test_gate_one_line_alone_no_in(self):
        """Только пересечение A без B → не должно засчитать 'in'."""
        ze = ZoneEvaluator(
            {"gate": {"line_a": [[0, 30], [100, 30]], "line_b": [[0, 70], [100, 70]]}},
            min_track_length=2, cooldown_frames=1,
        )
        # Кросс A только: с y=10 (под A) на y=50 (между A и B).
        ze.step(_make_track("t1", 50, 10, history_len=2), 0)
        r = ze.step(_make_track("t1", 50, 50, history_len=3), 1)
        # Пересек A, но не B → нет 'in' через двойную проверку.
        # Реализация: cross_a → запоминает b_side; cross_b → эмит. Без b-кросс события быть не должно.
        assert r is None

    def test_gate_misconfigured_not_configured(self):
        """gate без line_b → не configured."""
        ze = ZoneEvaluator(
            {"gate": {"line_a": [[0, 30], [100, 30]]}},  # нет line_b
            min_track_length=2,
        )
        assert not ze.configured
