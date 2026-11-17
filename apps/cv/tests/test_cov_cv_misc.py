"""
CV: подписи и clean() моделей, Celery-задачи, ветки эвристического детектора,
модельные детектор и оценщик с откатом на эвристику, ворота из двух линий,
сериализаторы.
"""
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest
from django.core.exceptions import ValidationError

from apps.accounts.tests.factories import TenantFactory
from apps.cameras.tests.factories import CameraDeviceFactory, CaptureFactory
from apps.core.tests.factories import LocationFactory, SpeciesFactory
from apps.cv import tasks
from apps.cv.models import (
    CountingCorrection,
    CountingEvent,
    DifficultFrame,
    HealthAssessment,
    HealthAssessmentEvidence,
    InferenceRun,
    UploadedVideo,
)
from apps.cv.pipelines import counting, health_scoring
from apps.cv.pipelines.counting import (
    CountingPipeline,
    Detection,
    HeuristicDetector,
    ModelBackedDetector,
    TrackState,
    ZoneEvaluator,
)
from apps.cv.serializers import DifficultFrameSerializer, UploadedVideoSerializer
from apps.cv.tests.factories import CountingSessionFactory, ModelVersionFactory

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
ZERO_ID = "00000000-0000-0000-0000-000000000000"


def counting_session(species=None):
    camera = CameraDeviceFactory()
    return CountingSessionFactory(tenant=camera.tenant, camera=camera, species=species or SpeciesFactory())


def trained_model(**kw):
    return ModelVersionFactory(is_baseline=False, weights_path="models/w.onnx", framework="onnx", **kw)


@pytest.mark.django_db
class TestModels:
    def test_str(self):
        species = SpeciesFactory()
        mv = ModelVersionFactory()
        session = counting_session(species)
        objects = [
            (InferenceRun(model_version=mv), "Запуск инференса"),
            (session, "Подсчёт:"),
            (CountingEvent(direction="in", occurred_at=NOW), "03:04:05"),
            (CountingCorrection(reason=CountingCorrection.Reason.choices[0][0], created_at=NOW), "02.01.2026"),
            (HealthAssessment(score=4, unknown_animal_ref="tag-7", species=species), "BCS 4: tag-7"),
            (HealthAssessment(score=2, species=species), "—"),
            (UploadedVideo(original_name="a.mp4"), "a.mp4"),
            (DifficultFrame(reason=DifficultFrame.Reason.choices[0][0], frame_index=12), "Спорный кадр 12"),
            (HealthAssessmentEvidence(feature_label="Рёбра", value_numeric=0.5), "Рёбра: 0.5"),
        ]
        for obj, part in objects:
            assert part in str(obj)

    def test_counting_session_foreign_objects(self):
        session = counting_session()
        session.clean()
        session.location = LocationFactory()
        with pytest.raises(ValidationError):
            session.clean()

    def test_health_assessment_clean(self):
        tenant = TenantFactory()
        base = {"tenant": tenant, "species": SpeciesFactory(), "unknown_animal_ref": "x", "assessed_at": NOW}
        HealthAssessment(score=3, confidence=0.5, **base).clean()
        bad = [
            HealthAssessment(score=9, **base),
            HealthAssessment(score=3, confidence=1.5, **base),
            HealthAssessment(score=3, **{**base, "unknown_animal_ref": ""}),
            HealthAssessment(score=3, source_capture=CaptureFactory(), **base),
        ]
        for obj in bad:
            with pytest.raises(ValidationError):
                obj.clean()


@pytest.mark.django_db
class TestTasks:
    def test_run_counting(self):
        assert tasks.run_counting_async.run(ZERO_ID) is None
        session = counting_session()
        mv = ModelVersionFactory()
        with mock.patch("apps.cv.services.run_counting_on_session") as run:
            assert tasks.run_counting_async.run(str(session.id), str(mv.id)) == str(session.id)
        assert run.call_args.kwargs["model_version"] == mv

    def test_score_health(self):
        capture = CaptureFactory()
        species = SpeciesFactory()
        mv = ModelVersionFactory()
        with mock.patch("apps.cv.services.score_health_from_capture",
                        return_value=SimpleNamespace(id="ha-1")) as score:
            got = tasks.score_health_async.run(str(capture.tenant_id), str(species.id), str(capture.id),
                                               animal_id=ZERO_ID, model_version_id=str(mv.id))
        assert got == "ha-1"
        assert score.call_args.kwargs["animal"] is None and score.call_args.kwargs["model_version"] == mv
        with mock.patch("apps.cv.services.score_health_from_capture",
                        return_value=SimpleNamespace(id="ha-2")) as score:
            tasks.score_health_async.run(str(capture.tenant_id), str(species.id), str(capture.id))
        assert score.call_args.kwargs["model_version"] is None

    def test_process_uploaded_video(self):
        result = SimpleNamespace(id="uv-1", status="completed", result_json={"in": 3})
        with mock.patch("apps.cv.services.process_uploaded_video", return_value=result), \
                mock.patch.object(UploadedVideo.objects, "filter", side_effect=RuntimeError("db")):
            got = tasks.process_uploaded_video_task.run(ZERO_ID, render_overlay=True)
        assert got == {"id": "uv-1", "status": "completed", "result": {"in": 3}}


class TestHeuristicDetector:
    def test_bad_input(self):
        det = HeuristicDetector()
        assert det.detect(None) == [] and det.detect(np.zeros((4, 4))) == []

    def frame(self, value):
        rgb = np.full((40, 40, 3), 255 - value, dtype=np.uint8)
        rgb[10:20, 10:20] = value
        return rgb

    def test_bright_and_dark(self):
        assert HeuristicDetector(mode="bright").detect(self.frame(250))
        assert HeuristicDetector(mode="dark").detect(self.frame(5))

    def test_animal_sized_blob_passes_default_threshold(self, settings):
        """Пятно с животное (4 % кадра) не отсекается порогом — иначе подсчёт без модели всегда 0."""
        rgb = np.full((100, 100, 3), 200, dtype=np.uint8)
        rgb[40:60, 40:60] = 20
        (det,) = HeuristicDetector().detect(rgb)
        assert settings.CV_DEFAULT_CONFIDENCE <= det.score < 1

    def test_area_limits_and_missing_scipy(self):
        assert HeuristicDetector(max_area_frac=0.01).detect(self.frame(250)) == []
        assert HeuristicDetector(min_area_frac=0.5).detect(self.frame(250)) == []
        with mock.patch.dict("sys.modules", {"scipy.ndimage": None}):
            assert HeuristicDetector().detect(self.frame(250)) == []


class Backend:
    def detect(self, rgb):
        return [Detection(bbox=(0, 0, 2, 2), score=0.9)]

    def score(self, rgb=None, depth=None, points=None):
        return {"score": 4, "confidence": 0.7, "explanation": "ok", "evidence": [{"feature_code": "f"}]}


@pytest.mark.django_db
class TestModelBacked:
    def test_detector_with_backend(self):
        mv = trained_model()
        with mock.patch("apps.cv.pipelines.registry.build_inference_backend", return_value=Backend()):
            det = counting.get_detector(mv)
        assert isinstance(det, ModelBackedDetector) and det.detect(None)[0].score == 0.9

    def test_detector_falls_back_without_backend(self):
        mv = trained_model()
        with mock.patch("apps.cv.pipelines.registry.build_inference_backend", return_value=None):
            assert isinstance(counting.get_detector(mv), HeuristicDetector)
            assert ModelBackedDetector(mv).detect(None) == []

    def test_scorer_with_and_without_backend(self):
        mv = trained_model(task="health_scoring")
        with mock.patch("apps.cv.pipelines.registry.build_health_scoring_backend", return_value=Backend()):
            scorer = health_scoring.get_scorer(mv, species_code="sheep")
        result = scorer.score(rgb=np.zeros((2, 2, 3)))
        assert result.score == 4 and result.source == "model" and mv.name in result.model_name
        with mock.patch("apps.cv.pipelines.registry.build_health_scoring_backend", return_value=None):
            assert isinstance(health_scoring.get_scorer(mv), health_scoring.BaselineHeuristicScorer)
            with pytest.raises(RuntimeError):
                health_scoring.ModelBackedScorer(mv).score()

    def test_baseline_rejects_2d_image(self):
        result = health_scoring.BaselineHeuristicScorer().score(rgb=np.zeros((4, 4)))
        assert result.score == 3 and result.confidence == 0.05


def track(x, age=5, tid="t1"):
    return TrackState(track_id=tid, bbox=(x - 1, 0, x + 1, 2), score=0.8, last_seen_frame=0,
                      centroid_history=[(x, 1.0)] * age)


class TestGateAndPipeline:
    @pytest.mark.parametrize("mode", ["into_pen", "out_of_pen"])
    def test_gate_counts_on_second_line(self, mode):
        zone = ZoneEvaluator({"gate": {"line_a": [[10, -100], [10, 100]], "line_b": [[20, -100], [20, 100]]}},
                             direction_mode=mode, min_track_length=1, cooldown_frames=0)
        results = [zone.step(track(x), i * 10) for i, x in enumerate((5, 15, 25))]
        assert results[:2] == [None, None] and results[2] in ("in", "out")

    def test_long_track_history_is_trimmed(self):
        tracker = counting.IoUTracker(iou_threshold=0.1)
        for frame in range(35):
            tracks = tracker.update([Detection(bbox=(0, 0, 10, 10), score=0.9)], frame)
        assert len(tracks[0].centroid_history) == 30

    def test_callback_error_unconfigured_zone_and_out(self):
        weak = SimpleNamespace(detect=lambda rgb: [Detection(bbox=(0, 0, 2, 2), score=0.1)])
        pipe = CountingPipeline(weak, min_score=0.5, difficult_callback=mock.Mock(side_effect=RuntimeError("x")))
        assert pipe.step(None, 0) == []
        assert not pipe.zone.configured

        pipe = CountingPipeline(SimpleNamespace(detect=lambda rgb: []), line=((0, 0), (0, 10)), min_score=0.1)
        trk = track(5)
        with mock.patch.object(pipe.tracker, "update", return_value=[trk]), \
                mock.patch.object(pipe.zone, "step", side_effect=["out", "in"]):
            events = pipe.step(None, 1) + pipe.step(None, 2)
        assert events[0].direction == "out" and pipe.raw_count_out == pipe.raw_count_in == 1 and pipe.average_confidence == 0.8

    def test_settings_unavailable(self):
        with mock.patch("django.conf.settings", new=SimpleNamespace(__getattr__=None)), \
                mock.patch.object(counting, "getattr", side_effect=RuntimeError("no settings"), create=True):
            assert counting._settings_default("CV_X", 7) == 7


@pytest.mark.django_db
class TestSerializers:
    def test_media_urls(self, settings):
        settings.MEDIA_URL = "/m/"
        uv = UploadedVideo(original_name="a.mp4", overlay_video_path="/out/o.mp4", report_csv_path="")
        ser = UploadedVideoSerializer()
        assert ser.get_overlay_video_url(uv) == "/m/out/o.mp4"
        assert ser.get_report_csv_url(uv) == ""

    def test_broken_preview(self):
        broken = mock.Mock()
        type(broken).url = mock.PropertyMock(side_effect=ValueError("no file"))
        assert DifficultFrameSerializer().get_preview_url(SimpleNamespace(preview_image=broken)) == ""
