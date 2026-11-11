"""
Тесты ZoneEvaluator (line / polygon / gate) и анти-двойной счёт.

Эти тесты не требуют БД — пайплайн pure-numpy/python. Поэтому им не нужен
@pytest.mark.django_db.
"""
from __future__ import annotations

from apps.cv.pipelines.counting import (
    TrackState,
    ZoneEvaluator,
    _point_in_polygon,
)


# ---------------------------------------------------------------------------
# point_in_polygon
# ---------------------------------------------------------------------------
class TestPointInPolygon:
    def test_inside_square(self):
        poly = [(0, 0), (10, 0), (10, 10), (0, 10)]
        assert _point_in_polygon((5, 5), poly)

    def test_outside_square(self):
        poly = [(0, 0), (10, 0), (10, 10), (0, 10)]
        assert not _point_in_polygon((20, 5), poly)

    def test_concave(self):
        # L-образный полигон.
        poly = [(0, 0), (10, 0), (10, 5), (5, 5), (5, 10), (0, 10)]
        assert _point_in_polygon((2, 2), poly)
        assert not _point_in_polygon((7, 7), poly)

    def test_degenerate_lt3(self):
        assert not _point_in_polygon((1, 1), [(0, 0), (1, 1)])


# ---------------------------------------------------------------------------
# ZoneEvaluator
# ---------------------------------------------------------------------------
def _make_track(track_id: str, x: float, y: float, history_len: int = 10):
    bbox = (int(x - 5), int(y - 5), int(x + 5), int(y + 5))
    centroids = [(x, y)] * history_len
    return TrackState(
        track_id=track_id, bbox=bbox, score=0.9,
        last_seen_frame=history_len,
        centroid_history=centroids,
    )


class TestZoneEvaluatorPolygon:
    def test_enter_then_exit_emits_two_events(self):
        ze = ZoneEvaluator(
            {"polygon": [[0, 0], [100, 0], [100, 100], [0, 100]]},
            min_track_length=2,
            cooldown_frames=1,
        )
        # Кадр 0: трек снаружи (init).
        t = _make_track("t1", 200, 200, history_len=2)
        assert ze.step(t, 0) is None
        # Кадр 1: трек заходит внутрь → "in".
        t = _make_track("t1", 50, 50, history_len=3)
        result = ze.step(t, 1)
        assert result == "in"
        # Кадр 5 (за пределами cooldown=1): выход → "out".
        t = _make_track("t1", 200, 200, history_len=4)
        # Перед этим даём cooldown пройти.
        for f in range(2, 5):
            ze.step(t, f)
        result2 = ze.step(t, 6)
        assert result2 == "out"

    def test_min_track_length_blocks_short_tracks(self):
        ze = ZoneEvaluator(
            {"polygon": [[0, 0], [100, 0], [100, 100], [0, 100]]},
            min_track_length=5,
        )
        # Трек только что появился (history_len=1) — не считается.
        t = _make_track("t1", 50, 50, history_len=1)
        assert ze.step(t, 0) is None


class TestZoneEvaluatorLine:
    def test_line_crossing_emits_event(self):
        ze = ZoneEvaluator(
            {"line": [[0, 50], [100, 50]]},
            min_track_length=2,
            cooldown_frames=1,
            direction_mode="into_pen",
        )
        # Перед линией — установить last_side != 0.
        t = _make_track("t1", 50, 10, history_len=2)
        ze.step(t, 0)
        # Перешёл за линию (вниз).
        t = _make_track("t1", 50, 90, history_len=3)
        result = ze.step(t, 1)
        # Должен быть либо "in", либо "out" — главное, что СОБЫТИЕ есть.
        assert result in ("in", "out")

    def test_cooldown_blocks_double_count(self):
        ze = ZoneEvaluator(
            {"line": [[0, 50], [100, 50]]},
            min_track_length=2,
            cooldown_frames=20,  # большой cooldown
            direction_mode="into_pen",
        )
        t1 = _make_track("t1", 50, 10, history_len=2)
        ze.step(t1, 0)
        t2 = _make_track("t1", 50, 90, history_len=3)
        first = ze.step(t2, 1)
        assert first is not None  # засчитан
        # На следующем кадре трек "плавает" туда-обратно — cooldown должен
        # подавить второе пересечение.
        t3 = _make_track("t1", 50, 10, history_len=4)
        second = ze.step(t3, 2)
        assert second is None
        t4 = _make_track("t1", 50, 90, history_len=5)
        third = ze.step(t4, 3)
        assert third is None  # ещё в cooldown


class TestZoneEvaluatorEmptyConfig:
    def test_no_zone_no_event(self):
        ze = ZoneEvaluator({}, min_track_length=1)
        assert not ze.configured
        t = _make_track("t1", 50, 50, history_len=2)
        assert ze.step(t, 0) is None
