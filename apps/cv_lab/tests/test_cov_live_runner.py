"""
Live-режим лаборатории: цикл захват → детекция → тик на поддельной камере
и детекторе, публикация тиков, превью-кадр, остановка из API и ошибки.
"""
import sys
from contextlib import contextmanager
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest

from apps.accounts.tests.factories import TenantFactory
from apps.cameras.tests.factories import CameraDeviceFactory
from apps.cv.pipelines.counting import Detection
from apps.cv.tests.factories import ModelVersionFactory
from apps.cv_lab.models import LabLiveSession, LabLiveTick, LabSession
from apps.cv_lab.services import live_runner as lr

cv2 = pytest.importorskip("cv2")
BGR = np.zeros((24, 32, 3), dtype=np.uint8)


class Clock:
    """monotonic/perf_counter растут на step за вызов; sleep мгновенный."""

    def __init__(self, step=0.3):
        self.now = 0.0
        self.step = step

    def monotonic(self):
        self.now += self.step
        return self.now

    def perf_counter(self):
        return self.now

    def sleep(self, s):
        pass

    def time(self):
        return 1_700_000_000.0


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    return tmp_path / "media"


@pytest.fixture
def live(db):
    tenant = TenantFactory()
    sess = LabSession.objects.create(tenant=tenant, name="live")
    return LabLiveSession.objects.create(lab_session=sess, camera=CameraDeviceFactory(tenant=tenant),
                                         model_version=ModelVersionFactory(), duration_sec_target=2)


def run(live, reads, detector, clock=None, on_read=None):
    reads = list(reads)

    def read():
        if on_read:
            on_read()
        return reads.pop(0) if len(reads) > 1 else reads[0]

    @contextmanager
    def capture(camera):
        yield SimpleNamespace(read=read)

    with mock.patch.object(lr, "open_capture", capture), \
            mock.patch.object(lr, "_load_detector", return_value=detector), \
            mock.patch.object(lr, "_gpu_sample", return_value=(None, None)), \
            mock.patch.object(lr, "time", clock or Clock()):
        return lr.run_live_session(live.id)


class TestRunLive:
    def test_ticks_preview_and_summary(self, live, media):
        detector = SimpleNamespace(detect=lambda rgb: [Detection(bbox=(2, 2, 12, 12), score=0.8,
                                                                 class_name="sheep")])
        redis = mock.Mock()
        fake_django_redis = SimpleNamespace(get_redis_connection=lambda alias: redis)
        with mock.patch.dict(sys.modules, {"django_redis": fake_django_redis}):
            summary = run(live, [(False, None), (True, BGR)], detector)
        live.refresh_from_db()
        assert live.status == LabLiveSession.Status.STOPPED and summary["n_detections"] == summary["n_frames"]
        assert LabLiveTick.objects.filter(live_session=live).count() == summary["n_frames"]
        assert (media / "cv_lab" / "live" / str(live.id) / "latest.jpg").exists()
        assert redis.publish.called
        assert lr.cache.get(f"cv_lab:live:{live.id}:last")["n_detections"] == 1

    def test_stop_from_api_and_detector_errors(self, live):
        detector = SimpleNamespace(detect=mock.Mock(side_effect=RuntimeError("cuda oom")))
        live.duration_sec_target = 3600
        live.save()

        def stop_after_first_frame():
            if LabLiveTick.objects.filter(live_session=live).exists():
                LabLiveSession.objects.filter(pk=live.pk).update(status=LabLiveSession.Status.STOPPED)

        with mock.patch.object(lr, "_render_overlay_jpeg", return_value=b""):
            summary = run(live, [(True, BGR)], detector, clock=Clock(step=1.0), on_read=stop_after_first_frame)
        assert summary["n_frames"] < 10 and summary["n_detections"] == 0

    def test_preview_error_and_buffer_flush(self, live):
        detector = SimpleNamespace(detect=lambda rgb: [])
        with mock.patch.object(lr, "_render_overlay_jpeg", side_effect=RuntimeError("codec")):
            summary = run(live, [(True, BGR)], detector, clock=Clock(step=0.1))
        assert LabLiveTick.objects.filter(live_session=live).count() == summary["n_frames"] > 1

    def test_already_running_and_failure(self, live):
        LabLiveSession.objects.filter(pk=live.pk).update(status=LabLiveSession.Status.RUNNING,
                                                         summary_json={"n_frames": 7})
        assert lr.run_live_session(live.id) == {"n_frames": 7}
        LabLiveSession.objects.filter(pk=live.pk).update(status=LabLiveSession.Status.PENDING)
        with mock.patch.object(lr, "_load_detector", side_effect=RuntimeError("no weights")), \
                pytest.raises(RuntimeError):
            lr.run_live_session(live.id)
        live.refresh_from_db()
        assert live.status == LabLiveSession.Status.FAILED and "no weights" in live.error_message


class TestHelpers:
    def test_publish_errors_are_swallowed(self):
        with mock.patch.object(lr.cache, "set", side_effect=RuntimeError("redis down")):
            lr._publish_tick("x", {"a": 1})

    def test_overlay_encode_failure(self):
        det = Detection(bbox=(1, 1, 5, 5), score=0.5, class_name="cow")
        assert lr._render_overlay_jpeg(BGR, [det]).startswith(b"\xff\xd8")
        with mock.patch.object(cv2, "imencode", return_value=(False, None)):
            assert lr._render_overlay_jpeg(BGR, []) == b""
