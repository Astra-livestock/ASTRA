"""Адаптер «видеофайл как камера» на поддельном cv2: пути, перемотка, троттлинг, форматы кадров."""
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest

from apps.cameras.adapters import video_file as vf
from apps.cameras.adapters.base import CameraError, CameraNotConnectedError, SdkUnavailableError
from apps.cameras.adapters.video_file import VideoFileCameraAdapter as Adapter
from apps.cameras.tests.test_cov_opencv_webcam import BGR, fast_time, make_cv2


@pytest.fixture
def clip(tmp_path):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"fake")
    return path


def opened(clip, behaviour=None, **config):
    cv2 = make_cv2({str(clip): behaviour or {}})
    cv2.CAP_PROP_POS_FRAMES = "POS"
    cv2.VideoCapture = (lambda f, _make=cv2.VideoCapture: _make(f, None))
    cv2.resize = lambda img, size: np.zeros((size[1], size[0], 3), dtype=np.uint8)
    cam = Adapter(config={"file_path": str(clip), **config})
    with mock.patch.object(vf, "_try_import_cv2", return_value=cv2):
        cam.open_camera()
        cam.open_camera()
    return cam, cv2


class TestResolvePath:
    def test_media_root_base_dir_and_cwd(self, settings, tmp_path, monkeypatch):
        media = tmp_path / "media"
        (media / "v").mkdir(parents=True)
        (media / "v" / "a.mp4").write_bytes(b"x")
        base = tmp_path / "base"
        (base / "demo").mkdir(parents=True)
        (base / "demo" / "b.mp4").write_bytes(b"x")
        settings.MEDIA_ROOT = str(media)
        settings.BASE_DIR = base
        assert vf._resolve_video_path("v/a.mp4").endswith("a.mp4")
        assert vf._resolve_video_path("demo/b.mp4").endswith("b.mp4")
        monkeypatch.chdir(tmp_path)
        (tmp_path / "c.mp4").write_bytes(b"x")
        settings.MEDIA_ROOT = ""
        settings.BASE_DIR = None
        assert vf._resolve_video_path("c.mp4") == "c.mp4"


class TestOpen:
    def test_open_props_and_close(self, clip):
        cam, _ = opened(clip, target_fps=0)
        assert (cam._actual_width, cam._actual_height, cam._frame_interval_s) == (640, 480, 0.0)
        cam.close_camera()
        cam.close_camera()

    def test_props_error(self, clip):
        cam, _ = opened(clip, {"get_error": True}, target_fps=10)
        assert cam._actual_width == 0 and cam._frame_interval_s == pytest.approx(0.1)

    def test_failures(self, clip):
        for behaviour, match in (({"init_error": True}, "init failed"), ({"opened": False}, "")):
            cv2 = make_cv2({str(clip): behaviour})
            cv2.VideoCapture = (lambda f, _make=cv2.VideoCapture: _make(f, None))
            with mock.patch.object(vf, "_try_import_cv2", return_value=cv2), pytest.raises(CameraError,
                                                                                           match=match):
                Adapter(config={"file_path": str(clip)}).open_camera()
        with mock.patch.object(vf, "_try_import_cv2", return_value=None), pytest.raises(SdkUnavailableError):
            Adapter(config={"file_path": str(clip)}).open_camera()

    def test_import(self):
        with mock.patch.dict("sys.modules", {"cv2": None}):
            assert vf._try_import_cv2() is None


class TestRead:
    def test_loop_with_seek(self, clip):
        cam, _ = opened(clip, {"reads": [(False, None), (True, BGR)]})
        assert cam._read_one() is BGR

    def test_loop_reopens_when_seek_fails(self, clip):
        cam, cv2 = opened(clip, {"reads": [(False, None)], "set_error": True})
        cv2.behaviours[str(clip)] = {"reads": [(True, BGR)]}
        assert cam._read_one() is BGR

    def test_no_loop_eof(self, clip):
        cam, _ = opened(clip, {"reads": [(False, None)]}, loop=False)
        with pytest.raises(CameraError):
            cam._read_one()

    def test_not_opened(self):
        with pytest.raises(CameraNotConnectedError):
            Adapter()._read_one()

    def test_capture_resize_and_throttle(self, clip):
        cam, _ = opened(clip, resolution=(8, 2), target_fps=1000)
        times = iter([0.0, 0.0, 5.0, 10.0, 10.0, 10.0, 10.0, 10.0, 10.0, 10.0])
        sleeps = []
        with mock.patch.object(vf, "time", SimpleNamespace(monotonic=lambda: next(times), sleep=sleeps.append)):
            assert cam.capture_rgb().rgb.shape == (2, 8, 3)
            assert cam.capture_rgb().metadata["frame_index"] == 2
        cam._frame_interval_s = 100
        cam._last_frame_ts = 0.0
        with mock.patch.object(vf, "time", SimpleNamespace(monotonic=lambda: 1.0, sleep=sleeps.append)):
            cam._maybe_throttle()
            cam._maybe_throttle()
        assert sleeps == [0.5]

    @pytest.mark.parametrize("frame,ok", [
        (np.zeros((4, 6, 4), dtype=np.uint8), True),
        (np.zeros((4, 6), dtype=np.uint8), True),
        (np.zeros((4, 6, 2), dtype=np.uint8), False),
    ])
    def test_shapes(self, clip, frame, ok):
        cam, _ = opened(clip, {"reads": [(True, frame)]})
        if ok:
            assert cam.capture_rgb().rgb.shape == (4, 6, 3)
        else:
            with pytest.raises(CameraError):
                cam.capture_rgb()

    def test_read_errors_and_timeout(self, clip):
        cam, _ = opened(clip, {"reads": [OSError("io")]}, read_timeout_s=3)
        with mock.patch.object(vf, "time", fast_time()), pytest.raises(CameraError, match="io"):
            cam.capture_rgb()
        cam._cap.reads = [(True, np.zeros((0,), dtype=np.uint8))]
        with mock.patch.object(vf, "time", fast_time()), pytest.raises(CameraError, match="timeout"):
            cam.capture_rgb()

    def test_opens_lazily(self, clip):
        cv2 = make_cv2({str(clip): {}})
        cv2.VideoCapture = (lambda f, _make=cv2.VideoCapture: _make(f, None))
        cam = Adapter(config={"file_path": str(clip)})
        with mock.patch.object(vf, "_try_import_cv2", return_value=cv2):
            assert cam.capture_rgb().rgb is not None
