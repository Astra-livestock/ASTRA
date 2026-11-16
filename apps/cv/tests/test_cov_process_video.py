"""
process_uploaded_video целиком: настоящее видео с белым квадратом, который
пересекает линию зоны; детектор находит яркое пятно. Проверяются события,
CSV, overlay, спорные кадры, живое превью и ветки ошибок.
"""
import shutil
from unittest import mock

import numpy as np
import pytest

from apps.accounts.tests.factories import TenantFactory
from apps.cameras.models import CameraDevice
from apps.cv import services
from apps.cv.models import CountingEvent, DifficultFrame, InferenceRun, ModelVersion, UploadedVideo
from apps.cv.pipelines import counting
from apps.cv.pipelines.counting import Detection

cv2 = pytest.importorskip("cv2")
W, H = 64, 48


class BrightBlobDetector:
    """Рамка вокруг пикселей ярче 128; на чётных кадрах — низкая уверенность."""

    def __init__(self):
        self.calls = 0

    def detect(self, rgb):
        self.calls += 1
        ys, xs = np.nonzero(rgb[:, :, 0] > 128)
        if len(xs) == 0:
            return []
        score = 0.9 if (self.calls // 2) % 3 else 0.1
        return [Detection(bbox=(int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())), score=score)]


@pytest.fixture
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    return tmp_path / "media"


@pytest.fixture
def clip(tmp_path):
    path = tmp_path / "walk.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter.fourcc(*"MJPG"), 10.0, (W, H))
    for i in range(20):
        frame = np.zeros((H, W, 3), dtype=np.uint8)
        x = 2 + i * 2
        frame[18:30, x:x + 10] = 255
        writer.write(frame)
    writer.release()
    return path


@pytest.fixture
def tenant(db):
    return TenantFactory()


def _uploaded(tenant, media, clip, **extra):
    dest = media / "cv_uploaded_videos" / "walk.avi"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(clip, dest)
    uv = UploadedVideo.objects.create(tenant=tenant, original_name="walk.avi", size_bytes=dest.stat().st_size,
                                      zone_config={"line": [[32, 0], [32, H - 1]]}, **extra)
    uv.file.name = "cv_uploaded_videos/walk.avi"
    uv.save(update_fields=["file"])
    return uv


@pytest.mark.django_db
class TestProcessUploadedVideo:
    def test_full_pipeline(self, tenant, media, clip):
        CameraDevice.objects.create(tenant=tenant, name="Cam", kind=CameraDevice.Kind.MOCK)
        model = ModelVersion.objects.create(name="blob", version="1", task="counting", framework="heuristic",
                                            is_baseline=True)
        uv = _uploaded(tenant, media, clip, model_version=model, frame_skip=1)
        with mock.patch.object(counting, "get_detector", return_value=BrightBlobDetector()), \
                mock.patch("apps.cv.services.time.monotonic", side_effect=[float(i) for i in range(1000)]):
            uv = services.process_uploaded_video(uploaded_video_id=uv.id, render_overlay=True,
                                                 max_difficult_frames=2)
        assert uv.status == UploadedVideo.Status.COMPLETED, uv.error_message
        assert uv.result_json["frames_processed"] == 20
        assert uv.report_csv_path.endswith("events.csv")
        assert uv.overlay_video_path.endswith("overlay.mp4")
        assert (media / uv.result_json["live_preview"]).exists()
        assert CountingEvent.objects.filter(session=uv.counting_session).count() == uv.result_json["events_total"]
        assert DifficultFrame.objects.filter(uploaded_video=uv).count() <= 2
        assert InferenceRun.objects.filter(model_version=model).exists()

        again = services.process_uploaded_video(uploaded_video_id=uv.id)
        assert again.status == UploadedVideo.Status.COMPLETED  # терминальный статус не перезапускается

    def test_failures_become_status(self, tenant, media, clip):
        uv = _uploaded(tenant, media, clip)
        with mock.patch("apps.cv.video_processing.probe_video", side_effect=RuntimeError("битый файл")):
            result = services.process_uploaded_video(uploaded_video_id=uv.id)
        assert result.status == UploadedVideo.Status.FAILED
        assert "битый файл" in result.error_message

    def test_without_cameras_uses_virtual_camera(self, tenant, media, clip):
        """На свежей установке камер нет — видео всё равно обрабатывается."""
        for _ in range(2):
            uv = _uploaded(tenant, media, clip)
            with mock.patch.object(counting, "get_detector", return_value=BrightBlobDetector()):
                uv = services.process_uploaded_video(uploaded_video_id=uv.id, save_difficult_frames=False)
            assert uv.status == UploadedVideo.Status.COMPLETED, uv.error_message
        camera = CameraDevice.objects.get(tenant=tenant)
        assert camera.kind == CameraDevice.Kind.VIDEO_FILE and not camera.is_active

    def test_overlay_and_csv_errors_are_not_fatal(self, tenant, media, clip):
        CameraDevice.objects.create(tenant=tenant, name="Cam", kind=CameraDevice.Kind.MOCK)
        uv = _uploaded(tenant, media, clip)
        with mock.patch.object(counting, "get_detector", return_value=BrightBlobDetector()), \
                mock.patch("apps.cv.video_processing.render_overlay_video", side_effect=RuntimeError("codec")), \
                mock.patch("apps.cv.video_processing.write_events_csv", side_effect=OSError("disk")), \
                mock.patch("apps.cv.video_processing.render_live_overlay_bgr", side_effect=RuntimeError("draw")):
            uv = services.process_uploaded_video(uploaded_video_id=uv.id, render_overlay=True,
                                                 save_difficult_frames=False)
        assert uv.status == UploadedVideo.Status.COMPLETED
        assert uv.overlay_video_path == "" and uv.report_csv_path == ""
        assert not DifficultFrame.objects.exists()

    def test_many_events_keep_last_eight(self, tenant, media, clip):
        from apps.cv.tests.test_cov_services_units import FakePipeline

        CameraDevice.objects.create(tenant=tenant, name="Cam", kind=CameraDevice.Kind.MOCK)
        uv = _uploaded(tenant, media, clip, frame_skip=1)
        with mock.patch.object(counting, "get_detector", return_value=BrightBlobDetector()), \
                mock.patch.object(counting, "CountingPipeline", FakePipeline):
            uv = services.process_uploaded_video(uploaded_video_id=uv.id)
        assert uv.result_json["events_total"] == 20
        assert len(uv.result_json["recent_events"]) == 8
