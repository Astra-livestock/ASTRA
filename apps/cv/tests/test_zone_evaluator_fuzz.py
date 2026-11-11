"""
Fuzz-тесты ZoneEvaluator на malformed zone_config.

Главная цель — НИКАКОЙ adversarial вход не должен:
  * Падать с неперехваченным исключением (вызов из CountingPipeline уронит worker).
  * Создавать configured zone из мусора (false-positive).
  * Зацикливаться (timeout > 1 сек на одном вызове).
"""
from __future__ import annotations

import math
import time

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


# ===========================================================================
# Empty / malformed config — должно НЕ быть configured
# ===========================================================================
class TestZoneConfigMalformed:
    def test_none_config(self):
        ze = ZoneEvaluator(None, min_track_length=2)
        assert not ze.configured

    def test_empty_dict(self):
        ze = ZoneEvaluator({}, min_track_length=2)
        assert not ze.configured

    def test_polygon_lt3_vertices(self):
        ze = ZoneEvaluator({"polygon": [[0, 0], [1, 1]]}, min_track_length=2)
        assert not ze.configured

    def test_polygon_empty_list(self):
        ze = ZoneEvaluator({"polygon": []}, min_track_length=2)
        assert not ze.configured

    def test_polygon_not_a_list(self):
        ze = ZoneEvaluator({"polygon": "not a list"}, min_track_length=2)
        assert not ze.configured

    def test_polygon_dict_not_list(self):
        ze = ZoneEvaluator({"polygon": {"a": 1}}, min_track_length=2)
        assert not ze.configured

    def test_line_one_point(self):
        ze = ZoneEvaluator({"line": [[1, 2]]}, min_track_length=2)
        assert not ze.configured

    def test_line_three_points(self):
        """Линия требует ровно 2 точки."""
        ze = ZoneEvaluator(
            {"line": [[0, 0], [50, 50], [100, 100]]}, min_track_length=2,
        )
        assert not ze.configured

    def test_gate_missing_line_b(self):
        ze = ZoneEvaluator(
            {"gate": {"line_a": [[0, 0], [100, 0]]}},
            min_track_length=2,
        )
        assert not ze.configured

    def test_gate_missing_line_a(self):
        ze = ZoneEvaluator(
            {"gate": {"line_b": [[0, 0], [100, 0]]}},
            min_track_length=2,
        )
        assert not ze.configured

    def test_gate_not_a_dict(self):
        ze = ZoneEvaluator({"gate": [[0, 0], [100, 0]]}, min_track_length=2)
        assert not ze.configured


# ===========================================================================
# point_in_polygon на адверсариальных входах
# ===========================================================================
class TestPointInPolygonAdversarial:
    def test_negative_coordinates_handled(self):
        poly = [(-100, -100), (100, -100), (100, 100), (-100, 100)]
        assert _point_in_polygon((0, 0), poly) is True
        assert _point_in_polygon((-200, 0), poly) is False

    def test_polygon_with_nan_coord_does_not_loop(self):
        """NaN в полигоне не должен зацикливать ray-casting."""
        poly = [(0, 0), (100, 0), (math.nan, 100), (0, 100)]
        # Любой результат True/False приемлем, главное — отвечает за < 1s
        start = time.time()
        try:
            _point_in_polygon((50, 50), poly)
        except (ValueError, TypeError):
            # Тоже приемлемо — отказ обработать NaN
            pass
        elapsed = time.time() - start
        assert elapsed < 1.0, f"point_in_polygon took {elapsed:.2f}s on NaN polygon"

    def test_huge_polygon_no_timeout(self):
        """10_000-вершинный полигон обрабатывается за < 1s."""
        n = 10_000
        # Полигон — окружность из n точек
        poly = [
            (math.cos(2 * math.pi * i / n) * 1000, math.sin(2 * math.pi * i / n) * 1000)
            for i in range(n)
        ]
        start = time.time()
        result = _point_in_polygon((0, 0), poly)
        elapsed = time.time() - start
        assert isinstance(result, bool)
        assert elapsed < 1.0, f"point_in_polygon took {elapsed:.2f}s on 10K poly"

    def test_zero_area_polygon_no_crash(self):
        """Все точки совпадают — полигон нулевой площади."""
        poly = [(50, 50), (50, 50), (50, 50)]
        result = _point_in_polygon((50, 50), poly)
        assert isinstance(result, bool)


# ===========================================================================
# step() на адверсариальных треках
# ===========================================================================
class TestZoneEvaluatorAdversarialTracks:
    def test_step_with_empty_history_no_crash(self):
        ze = ZoneEvaluator(
            {"polygon": [[0, 0], [100, 0], [100, 100], [0, 100]]},
            min_track_length=2,
        )
        t = TrackState(
            track_id="t1", bbox=(45, 45, 55, 55), score=0.9,
            last_seen_frame=0, centroid_history=[],
        )
        # track_age=0 < min=2 → блок, не должно падать
        assert ze.step(t, 0) is None

    def test_step_with_negative_frame_index(self):
        """Отрицательный frame_index — не должен крашить."""
        ze = ZoneEvaluator(
            {"polygon": [[0, 0], [100, 0], [100, 100], [0, 100]]},
            min_track_length=2, cooldown_frames=1,
        )
        t = _make_track("t1", 50, 50, history_len=3)
        # Может вернуть событие или None — главное не упасть
        result = ze.step(t, -100)
        assert result in (None, "in", "out")

    def test_step_with_huge_frame_index(self):
        ze = ZoneEvaluator(
            {"polygon": [[0, 0], [100, 0], [100, 100], [0, 100]]},
            min_track_length=2, cooldown_frames=1,
        )
        t = _make_track("t1", 50, 50, history_len=3)
        result = ze.step(t, 10**18)
        assert result in (None, "in")

    def test_many_tracks_distinct_state(self):
        """ze хранит per-track state — 100 треков не должны течь память бесконечно."""
        ze = ZoneEvaluator(
            {"polygon": [[0, 0], [100, 0], [100, 100], [0, 100]]},
            min_track_length=2, cooldown_frames=1,
        )
        for i in range(100):
            t = _make_track(f"t{i}", 50, 50, history_len=3)
            ze.step(t, 0)
        # state хранится только за тех треков, которые видели
        assert len(ze._states) == 100  # type: ignore[attr-defined]
