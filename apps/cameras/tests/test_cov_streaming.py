"""MJPEG-превью и SSE-потоки камер: генераторы и представления (время подменено)."""
import contextlib
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras import streaming
from apps.cameras.adapters import CameraBusyError, CameraError, SdkUnavailableError
from apps.cameras.models import MultiCameraSession, MultiCameraSessionDevice, RecordingSession
from apps.cameras.tests.factories import (
    CameraDeviceFactory,
    MultiCameraSessionFactory,
    RecordingSessionFactory,
)

RGB = np.zeros((8, 8, 3), dtype=np.uint8)


def fake_time(values=None):
    """monotonic растёт на 1 при каждом вызове (или идёт по values); sleep ничего не ждёт."""
    counter = iter(values if values is not None else range(1000))
    return SimpleNamespace(monotonic=lambda: float(next(counter)), sleep=lambda s: None)


class FakeAdapter:
    def __init__(self, frames):
        self.frames = list(frames)

    def get_stream_frame(self):
        item = self.frames.pop(0)
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(rgb=item)


def fake_manager(adapter=None, error=None):
    @contextlib.contextmanager
    def acquire(*a, **kw):
        if error:
            raise error
        yield adapter

    return SimpleNamespace(acquire=acquire)


def _run(gen_factory, manager, **kw):
    with mock.patch.object(streaming.CameraManager, "instance", return_value=manager), \
            mock.patch.object(streaming, "time", fake_time()):
        return list(gen_factory(**kw))


class TestHelpers:
    def test_encode_jpeg(self):
        assert streaming._encode_jpeg(None) == b""
        assert streaming._encode_jpeg(RGB).startswith(b"\xff\xd8")
        gray = np.zeros((4, 4), dtype=np.uint8)
        assert streaming._encode_jpeg(gray).startswith(b"\xff\xd8")

    def test_error_part_fallback(self):
        with mock.patch("PIL.Image.new", side_effect=RuntimeError("no PIL")):
            assert streaming._error_jpeg_part("x").startswith(b"--frame")

    def test_sse_event(self):
        assert streaming._sse_event({"a": 1}, event="e", retry_ms=10).startswith(b"event: e\nretry: 10\n")


@pytest.mark.django_db
class TestMjpegGenerator:
    @pytest.fixture
    def camera(self):
        return CameraDeviceFactory()

    def gen(self, camera, manager, **kw):
        return _run(lambda **k: streaming._camera_mjpeg_generator(camera, **k), manager, **kw)

    def test_frames_until_max_frames(self, camera):
        parts = self.gen(camera, fake_manager(FakeAdapter([RGB, RGB, RGB])), max_frames=2)
        assert len(parts) == 2 and all(p.startswith(b"--frame") for p in parts)

    def test_deadline(self, camera):
        assert self.gen(camera, fake_manager(FakeAdapter([RGB] * 10)), max_duration_sec=3)

    def test_empty_jpeg_is_skipped(self, camera):
        with mock.patch.object(streaming, "_encode_jpeg", return_value=b""):
            assert self.gen(camera, fake_manager(FakeAdapter([RGB])), max_frames=1) == []

    @pytest.mark.parametrize("frames", [[CameraError("lost")], [NotImplementedError()], [None]])
    def test_frame_errors(self, camera, frames):
        assert len(self.gen(camera, fake_manager(FakeAdapter(frames)))) == 1

    @pytest.mark.parametrize("error", [CameraBusyError("busy"), SdkUnavailableError("no sdk"),
                                       RuntimeError("boom")])
    def test_acquire_errors(self, camera, error):
        assert len(self.gen(camera, fake_manager(error=error))) == 1


@pytest.mark.django_db
class TestRecordingSse:
    def test_progress_then_finished(self):
        rec = RecordingSessionFactory(status=RecordingSession.Status.RUNNING)
        statuses = iter([RecordingSession.Status.RUNNING, RecordingSession.Status.RUNNING,
                         RecordingSession.Status.COMPLETED])

        def refresh():
            RecordingSession.objects.filter(pk=rec.pk).update(status=next(statuses))
            RecordingSession.refresh_from_db(rec)

        with mock.patch.object(rec, "refresh_from_db", side_effect=refresh), \
                mock.patch.object(streaming, "time", fake_time()):
            events = list(streaming._recording_sse_generator(rec))
        kinds = [e.split(b"\n", 1)[0] for e in events]
        assert kinds == [b"event: status_changed", b"event: progress", b"event: status_changed",
                         b"event: finished"]

    def test_deleted_and_deadline(self):
        rec = RecordingSessionFactory()
        with mock.patch.object(streaming, "time", fake_time()):
            assert len(list(streaming._recording_sse_generator(rec, max_duration_sec=3))) >= 1
        RecordingSession.objects.filter(pk=rec.pk).delete()
        with mock.patch.object(streaming, "time", fake_time()):
            assert list(streaming._recording_sse_generator(rec))[0].startswith(b"event: error")


@pytest.mark.django_db
class TestMultiSse:
    def test_devices_progress_and_finish(self):
        multi = MultiCameraSessionFactory(status=MultiCameraSession.Status.RUNNING)
        rec = RecordingSessionFactory(tenant=multi.tenant)
        MultiCameraSessionDevice.objects.create(tenant=multi.tenant, multi_session=multi, camera=rec.camera,
                                                recording=rec)
        MultiCameraSessionDevice.objects.create(tenant=multi.tenant, multi_session=multi,
                                                camera=CameraDeviceFactory(tenant=multi.tenant))
        statuses = iter([MultiCameraSession.Status.RUNNING, MultiCameraSession.Status.RUNNING,
                         MultiCameraSession.Status.COMPLETED])

        def refresh():
            MultiCameraSession.objects.filter(pk=multi.pk).update(status=next(statuses))
            MultiCameraSession.refresh_from_db(multi)

        with mock.patch.object(multi, "refresh_from_db", side_effect=refresh), \
                mock.patch.object(streaming, "time", fake_time()):
            events = list(streaming._multi_camera_sse_generator(multi))
        assert events[-1].startswith(b"event: finished") and b"recording_status" in events[0]

    def test_deleted_and_deadline(self):
        multi = MultiCameraSessionFactory()
        with mock.patch.object(streaming, "time", fake_time()):
            assert list(streaming._multi_camera_sse_generator(multi, max_duration_sec=3))
        MultiCameraSession.objects.filter(pk=multi.pk).delete()
        with mock.patch.object(streaming, "time", fake_time()):
            assert list(streaming._multi_camera_sse_generator(multi))[0].startswith(b"event: error")


@pytest.mark.django_db
class TestViews:
    @pytest.fixture
    def tenant(self):
        return TenantFactory()

    @pytest.fixture
    def api(self, tenant):
        c = APIClient()
        c.force_authenticate(UserFactory(role="admin", tenant=tenant))
        return c

    def test_mjpeg_view(self, api, tenant):
        camera = CameraDeviceFactory(tenant=tenant)
        url = f"/api/cameras/{camera.id}/preview-mjpeg/"
        with mock.patch.object(streaming, "_camera_mjpeg_generator", return_value=iter([b"x"])) as gen:
            resp = api.get(url, {"fps": "99", "quality": "1", "max_duration": "1"})
            assert resp.status_code == 200 and resp["X-Accel-Buffering"] == "no"
            assert gen.call_args.kwargs == {"fps": 30, "quality": 10, "max_duration_sec": 5}
            api.get(url, {"fps": "x", "quality": "y", "max_duration": "z"})
            assert gen.call_args.kwargs == {"fps": 5, "quality": 70, "max_duration_sec": 300}
        other = CameraDeviceFactory()
        assert api.get(f"/api/cameras/{other.id}/preview-mjpeg/").status_code == 403

    def test_recording_view(self, api, tenant):
        rec = RecordingSessionFactory(tenant=tenant)
        url = f"/api/recordings/{rec.id}/stream/"
        with mock.patch.object(streaming, "_recording_sse_generator", return_value=iter([b"x"])) as gen:
            assert api.get(url, {"interval": "0.1", "max_duration": "1"}).status_code == 200
            assert gen.call_args.kwargs == {"interval_sec": 0.5, "max_duration_sec": 10}
            api.get(url, {"interval": "x", "max_duration": "y"})
            assert gen.call_args.kwargs == {"interval_sec": 1.0, "max_duration_sec": 3600}
        assert api.get(f"/api/recordings/{RecordingSessionFactory().id}/stream/").status_code == 403

    def test_multi_view(self, api, tenant):
        multi = MultiCameraSessionFactory(tenant=tenant)
        url = f"/api/multi-camera-sessions/{multi.id}/stream/"
        with mock.patch.object(streaming, "_multi_camera_sse_generator", return_value=iter([b"x"])) as gen:
            assert api.get(url, {"interval": "50", "max_duration": "999999"}).status_code == 200
            assert gen.call_args.kwargs == {"interval_sec": 10.0, "max_duration_sec": 86400}
            api.get(url, {"interval": "x", "max_duration": "y"})
            assert gen.call_args.kwargs == {"interval_sec": 1.5, "max_duration_sec": 3600}
        other = MultiCameraSessionFactory()
        assert api.get(f"/api/multi-camera-sessions/{other.id}/stream/").status_code == 403

    def test_status_view(self, api, tenant):
        camera = CameraDeviceFactory(tenant=tenant)
        with mock.patch.object(streaming, "time", fake_time([0, 1, 2, 10_000])):
            resp = api.get(f"/api/cameras/{camera.id}/status-stream/")
            events = list(resp.streaming_content)
        assert events[0].startswith(b"event: status_changed")
        assert events[1].startswith(b"event: heartbeat")
        other = CameraDeviceFactory()
        assert api.get(f"/api/cameras/{other.id}/status-stream/").status_code == 403
