"""Тесты CV-пайплайнов: counting и health scoring (baseline)."""
import numpy as np
import pytest

from apps.cv.pipelines.counting import (
    CountingPipeline,
    Detection,
    HeuristicDetector,
    IoUTracker,
    _iou,
    _side_of_line,
)
from apps.cv.pipelines.health_scoring import (
    BaselineHeuristicScorer,
    get_scorer,
)


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------
class TestIou:
    def test_full_overlap(self):
        assert _iou((0, 0, 10, 10), (0, 0, 10, 10)) == pytest.approx(1.0)

    def test_no_overlap(self):
        assert _iou((0, 0, 10, 10), (20, 20, 30, 30)) == 0.0

    def test_partial(self):
        v = _iou((0, 0, 10, 10), (5, 5, 15, 15))
        # Inter = 5*5=25; Union = 100+100-25 = 175
        assert v == pytest.approx(25 / 175)


class TestSideOfLine:
    def test_above(self):
        # Линия снизу вверх (0,0)→(0,10); точка (5, 5) справа от линии.
        s = _side_of_line((5, 5), ((0, 0), (0, 10)))
        assert s != 0

    def test_on_line(self):
        s = _side_of_line((0, 5), ((0, 0), (0, 10)))
        assert s == 0

    def test_opposite_sides(self):
        line = ((0, 5), (10, 5))
        a = _side_of_line((5, 0), line)
        b = _side_of_line((5, 10), line)
        assert a * b < 0  # разные знаки


# ---------------------------------------------------------------------------
# Detector
# ---------------------------------------------------------------------------
class TestHeuristicDetector:
    def test_empty_image(self):
        det = HeuristicDetector()
        img = np.full((100, 100, 3), 200, dtype=np.uint8)  # светлый фон
        result = det.detect(img)
        # Тёмных пятен нет → детекций нет (или очень мало).
        assert len(result) == 0

    def test_dark_blob(self):
        det = HeuristicDetector(min_area_frac=0.001)
        img = np.full((100, 100, 3), 200, dtype=np.uint8)
        img[30:60, 30:60] = 20  # тёмное пятно
        results = det.detect(img)
        assert len(results) >= 1
        det0 = results[0]
        x1, y1, x2, y2 = det0.bbox
        # Bbox должен покрывать пятно (с допуском).
        assert x1 <= 40 and x2 >= 50
        assert y1 <= 40 and y2 >= 50


# ---------------------------------------------------------------------------
# Tracker
# ---------------------------------------------------------------------------
class TestIoUTracker:
    def test_new_track(self):
        tr = IoUTracker()
        dets = [Detection(bbox=(0, 0, 10, 10), score=0.9)]
        tracks = tr.update(dets, frame_index=0)
        assert len(tracks) == 1
        assert tracks[0].track_id

    def test_continuation(self):
        tr = IoUTracker()
        tr.update([Detection(bbox=(0, 0, 10, 10), score=0.9)], 0)
        tracks = tr.update([Detection(bbox=(1, 1, 11, 11), score=0.85)], 1)
        # Тот же трек продолжается.
        assert len(tracks) == 1

    def test_history_length_equals_observations(self):
        """Регрессия: новый трек получал центр дважды, и min_track_length=3 срабатывал на 2-м наблюдении."""
        tr = IoUTracker()
        tracks = tr.update([Detection(bbox=(0, 0, 10, 10), score=0.9)], 0)
        assert len(tracks[0].centroid_history) == 1
        tracks = tr.update([Detection(bbox=(1, 1, 11, 11), score=0.9)], 1)
        assert len(tracks[0].centroid_history) == 2

    @pytest.mark.parametrize(("min_track_length", "expected_in"), [(3, 0), (2, 1)])
    def test_crossing_between_first_and_second_observation(self, min_track_length, expected_in):
        """Трек пересёк линию между 1-м и 2-м кадром и ушёл вниз: при min_track_length=3 не засчитан."""
        pipeline = CountingPipeline(detector=None, zone_config={"line": [[0, 50], [200, 50]]},
                                    direction_mode="both", min_score=0.0,
                                    min_track_length=min_track_length, cooldown_frames=0)
        for frame, y in enumerate((40, 55, 60, 65, 70)):
            pipeline.step(None, frame, detections=[Detection(bbox=(80, y - 20, 120, y + 20), score=0.9)])
        assert pipeline.raw_count_in + pipeline.raw_count_out == expected_in

    def test_lost_track_removed(self):
        tr = IoUTracker(max_missing_frames=2)
        tr.update([Detection(bbox=(0, 0, 10, 10), score=0.9)], 0)
        tr.update([], 1)
        tr.update([], 2)
        tracks = tr.update([], 5)
        assert len(tracks) == 0


# ---------------------------------------------------------------------------
# Counting pipeline
# ---------------------------------------------------------------------------
class TestCountingPipeline:
    def test_no_crossing_no_count(self):
        det = HeuristicDetector(min_area_frac=0.001)
        line = ((50, 0), (50, 100))
        pipeline = CountingPipeline(detector=det, line=line, min_score=0.0)
        # Один кадр — пересечений нет.
        img = np.full((100, 100, 3), 200, dtype=np.uint8)
        img[40:60, 20:40] = 20
        events = pipeline.step(img, 0)
        assert events == []
        assert pipeline.raw_count_in == 0
        assert pipeline.raw_count_out == 0

    def test_crossing_increments_count(self):
        # Кастомный детектор, который всегда возвращает один bbox на нужной
        # позиции — независимо от пиксельной эвристики. Тестируем геометрию
        # пересечения линии, а не качество детектора.
        class _StubDetector:
            def __init__(self):
                self.frames_seen = 0

            def detect(self, _rgb):
                self.frames_seen += 1
                # Кадр 0: bbox слева; кадр 1: справа.
                if self.frames_seen == 1:
                    return [Detection(bbox=(20, 40, 40, 60), score=0.9)]
                return [Detection(bbox=(60, 40, 80, 60), score=0.9)]

        line = ((50, 0), (50, 100))
        pipeline = CountingPipeline(
            detector=_StubDetector(), line=line, direction_mode="into_pen", min_score=0.5,
        )
        img = np.full((100, 100, 3), 200, dtype=np.uint8)
        pipeline.step(img, 0)
        pipeline.step(img, 1)
        # IoU-tracker должен соединить bbox-ы в один трек, увидеть пересечение.
        # Если IoU нулевой (bbox не пересекаются), создаётся НОВЫЙ трек —
        # учим пересечение через side-of-line. Старый трек ушёл по таймауту.
        # Здесь bbox-ы не перекрываются → треков два → счёта нет.
        # Это намеренное поведение IoU-tracker: для гладкого движения
        # достаточно перекрытия между кадрами.
        # Проверим обратную ветвь — медленное движение с перекрытием:
        class _SmoothStubDetector:
            def __init__(self):
                self.frames_seen = 0

            def detect(self, _rgb):
                self.frames_seen += 1
                # Перемещение на 8px за кадр — bbox перекрываются; центр (29, 37, 45, 53, …)
                # пересекает линию x=50 на 4-м наблюдении, после min_track_length=3.
                offset = (self.frames_seen - 1) * 8
                x1, x2 = 4 + offset, 54 + offset
                return [Detection(bbox=(x1, 40, x2, 60), score=0.9)]

        pipeline = CountingPipeline(
            detector=_SmoothStubDetector(), line=line, direction_mode="into_pen", min_score=0.5,
        )
        for i in range(6):
            pipeline.step(img, i)
        assert pipeline.raw_count_in + pipeline.raw_count_out >= 1


# ---------------------------------------------------------------------------
# Health scoring
# ---------------------------------------------------------------------------
class TestBaselineHealthScorer:
    def test_no_rgb_neutral_score(self):
        scorer = BaselineHeuristicScorer(species_code="sheep")
        r = scorer.score(rgb=None)
        assert r.score == 3
        assert r.confidence < 0.3
        assert "цветного снимка" in r.explanation
        assert r.source == "baseline_heuristic"

    def test_score_with_dark_silhouette(self):
        scorer = BaselineHeuristicScorer(species_code="sheep")
        img = np.full((200, 200, 3), 200, dtype=np.uint8)
        img[50:150, 50:150] = 30
        r = scorer.score(rgb=img)
        assert 1 <= r.score <= 5
        assert r.confidence > 0
        assert len(r.evidence) > 0
        # Должна быть хотя бы одна evidence-запись с числом.
        assert any("value_numeric" in e for e in r.evidence)

    def test_species_specific_explanation(self):
        for sp in ["sheep", "goat", "cattle_dairy", "cattle_beef", "horse"]:
            r = BaselineHeuristicScorer(species_code=sp).score(rgb=np.full((100, 100, 3), 100, dtype=np.uint8))
            assert r.explanation
            assert 1 <= r.score <= 5


class TestGetScorer:
    def test_no_model_returns_baseline(self):
        s = get_scorer(model_version=None, species_code="sheep")
        assert isinstance(s, BaselineHeuristicScorer)

    def test_baseline_model_version(self, db):
        from apps.cv.tests.factories import ModelVersionFactory

        mv = ModelVersionFactory(is_baseline=True, framework="heuristic", weights_path="")
        s = get_scorer(model_version=mv, species_code="sheep")
        assert isinstance(s, BaselineHeuristicScorer)
