"""Ветки сервисов CV: подсчёт по снимкам сессии, корректировки, оценка состояния, спорные кадры."""
import io
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest
from PIL import Image

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras import services as cam_services
from apps.cameras import storage
from apps.cameras.models import CameraDevice, Capture
from apps.core.tests.factories import AnimalFactory, SpeciesFactory
from apps.cv import services
from apps.cv.models import (
    CountingEvent,
    CountingSession,
    DifficultFrame,
    HealthAssessment,
    InferenceRun,
    ModelVersion,
)


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")


@pytest.fixture
def tenant(db):
    return TenantFactory()


@pytest.fixture
def user(tenant):
    return UserFactory(role="admin", tenant=tenant)


@pytest.fixture
def camera(tenant):
    return CameraDevice.objects.create(tenant=tenant, name="Mock", kind=CameraDevice.Kind.MOCK,
                                       status=CameraDevice.Status.ONLINE)


@pytest.fixture
def cam_session(tenant, camera, user):
    s = cam_services.start_session(tenant=tenant, camera=camera, operator=user)
    for _ in range(2):
        cam_services.capture_rgb_for_session(session=s)
    return s


@pytest.fixture
def model(db):
    return ModelVersion.objects.create(name="m", version="1", task="counting", framework="heuristic",
                                       is_baseline=True)


def _counting(tenant, camera, cam_session=None, **kw):
    return CountingSession.objects.create(tenant=tenant, camera=camera, species=SpeciesFactory(),
                                          camera_session=cam_session,
                                          zone_config={"line": [[0, 10], [100, 10]]}, **kw)


class FakePipeline:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.raw_count_in = 1
        self.raw_count_out = 0
        self.average_confidence = 0.9

    def step(self, rgb, idx, detections=None):
        return [SimpleNamespace(direction="in" if idx % 2 == 0 else "out", track_id=f"t{idx}", score=0.9,
                                bbox=(1, 2, 3, 4))]

    def params_snapshot(self):
        return {"detector": "model", "min_score": 0.25}


@pytest.mark.django_db
class TestRunCountingOnSession:
    def test_runs_over_session_captures(self, tenant, camera, cam_session, model):
        cs = _counting(tenant, camera, cam_session, direction=CountingSession.Direction.OUT_OF_PEN)
        with mock.patch.object(services, "CountingPipeline", FakePipeline):
            cs = services.run_counting_on_session(counting_session=cs, model_version=model)
        assert cs.status == CountingSession.Status.AWAITING_REVIEW
        assert CountingEvent.objects.filter(session=cs).count() == 2
        assert InferenceRun.objects.filter(model_version=model).exists()

    def test_skips_unreadable_and_dry_run(self, tenant, camera, cam_session):
        cs = _counting(tenant, camera, cam_session)
        caps = list(Capture.objects.filter(session=cam_session))
        gray = io.BytesIO()
        Image.fromarray(np.zeros((4, 4), dtype=np.uint8)).save(gray, format="PNG")
        storage.write_bytes("tests/gray.png", gray.getvalue())
        storage.write_bytes("tests/broken.png", b"not an image")
        Capture.objects.filter(pk=caps[0].pk).update(file_path="tests/gray.png")
        Capture.objects.filter(pk=caps[1].pk).update(file_path="tests/broken.png")
        empty = SimpleNamespace(file_path="")
        frames = [*Capture.objects.filter(session=cam_session).order_by("captured_at"), empty]
        with mock.patch.object(services, "CountingPipeline", FakePipeline):
            services.run_counting_on_session(counting_session=cs, frame_captures=frames, save_events=False)
        assert not CountingEvent.objects.filter(session=cs).exists()

    def test_guards(self, tenant, camera):
        done = _counting(tenant, camera, status=CountingSession.Status.AWAITING_REVIEW)
        with pytest.raises(ValueError):
            services.run_counting_on_session(counting_session=done)
        orphan = _counting(tenant, camera)
        with pytest.raises(ValueError):
            services.run_counting_on_session(counting_session=orphan)


@pytest.mark.django_db
class TestCorrectionsAndHealth:
    def test_negative_correction(self, tenant, camera, user):
        cs = _counting(tenant, camera)
        with pytest.raises(ValueError):
            services.apply_counting_correction(counting_session=cs, after_in=-1, after_out=0,
                                               reason="other", user=user)

    def test_health_permissions_and_model_run(self, tenant, cam_session, user, model):
        capture = Capture.objects.filter(session=cam_session).first()
        species = SpeciesFactory(code="sheep")
        other = TenantFactory()
        with pytest.raises(PermissionError):
            services.score_health_from_capture(tenant=other, species=species, capture=capture)
        with pytest.raises(PermissionError):
            services.score_health_from_capture(tenant=tenant, species=species, capture=None,
                                               animal=AnimalFactory(tenant=other))
        ha = services.score_health_from_capture(tenant=tenant, species=species, capture=capture,
                                                model_version=model, unknown_animal_ref="track-1")
        assert ha.inference_run is not None
        with pytest.raises(PermissionError):
            services.override_health_assessment(parent=ha, new_score=3, new_explanation="x",
                                                reviewer=UserFactory(role="admin", tenant=other))
        assert HealthAssessment.objects.filter(tenant=tenant).count() == 1


@pytest.mark.django_db
class TestDifficultFrame:
    def _call(self, tenant, **kw):
        return services._save_difficult_frame(
            tenant=tenant, uploaded_video=None, counting_session=None, model_version=None,
            frame_index=1, timestamp_sec=0.1, reason="all_low_confidence", detections=[],
            rgb=np.zeros((4, 4, 3), dtype=np.uint8), **kw)

    def test_saved_with_preview(self, tenant):
        df = self._call(tenant)
        assert df is not None and df.preview_image

    def test_preview_failure_keeps_record(self, tenant):
        with mock.patch("PIL.Image.fromarray", side_effect=ValueError("bad array")):
            df = self._call(tenant)
        assert df is not None and not df.preview_image

    def test_create_failure_returns_none(self, tenant):
        with mock.patch.object(DifficultFrame.objects, "create", side_effect=RuntimeError("db")):
            assert self._call(tenant) is None
