"""USB-адаптер OpenCV на поддельном cv2: поиск устройств по ОС, открытие, чтение кадров."""
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest

from apps.cameras.adapters import opencv_webcam as ow
from apps.cameras.adapters.base import (
    CameraError,
    CameraNotConnectedError,
    NotSupportedError,
    SdkUnavailableError,
)
from apps.cameras.adapters.opencv_webcam import OpenCVCameraAdapter as Adapter

BGR = np.zeros((4, 6, 3), dtype=np.uint8)


class Capture:
    """Поведение задаётся словарём behaviours[source]."""

    def __init__(self, cv2, source, backend):
        b = cv2.behaviours.get(source, {})
        if b.get("init_error"):
            raise RuntimeError("driver")
        self.b = b
        self.reads = list(b.get("reads", [(True, BGR)]))
        self.released = False

    def isOpened(self):  # noqa: N802 — имя из API cv2
        return self.b.get("opened", True)

    def read(self):
        item = self.reads.pop(0) if len(self.reads) > 1 else self.reads[0]
        if isinstance(item, Exception):
            raise item
        return item

    def set(self, prop, value):
        if self.b.get("set_error"):
            raise RuntimeError("ro")

    def get(self, prop):
        if self.b.get("get_error"):
            raise RuntimeError("no props")
        return {"W": 640, "H": 480, "FPS": 0}[prop]

    def release(self):
        self.released = True


def make_cv2(behaviours=None, none_for=()):
    cv2 = SimpleNamespace(__version__="4.10", CAP_ANY=0, CAP_MSMF=1400, CAP_DSHOW=700, CAP_V4L2=200,
                          CAP_AVFOUNDATION=1200, CAP_PROP_FRAME_WIDTH="W", CAP_PROP_FRAME_HEIGHT="H",
                          CAP_PROP_FPS="FPS", CAP_PROP_BUFFERSIZE="BUF")
    cv2.behaviours = behaviours or {}
    cv2.VideoCapture = lambda source, backend: None if source in none_for else Capture(cv2, source, backend)
    return cv2


def patch_cv2(cv2):
    return mock.patch.object(ow, "_try_import_cv2", return_value=cv2)


def fast_time():
    counter = iter(range(10_000))
    return SimpleNamespace(monotonic=lambda: float(next(counter)), sleep=lambda s: None)


class TestBackends:
    @pytest.mark.parametrize("system,expected", [("Windows", 1400), ("Linux", 200), ("Darwin", 1200),
                                                 ("SunOS", 0)])
    def test_preferred(self, system, expected):
        with mock.patch.object(ow.platform, "system", return_value=system):
            assert ow._preferred_backend(make_cv2()) == expected

    def test_by_name(self):
        cv2 = make_cv2()
        assert ow._backend_id(cv2, "DSHOW") == 700
        assert ow._backend_id(cv2, "unknown") == 0

    def test_import(self):
        with mock.patch.dict("sys.modules", {"cv2": None}):
            assert ow._try_import_cv2() is None
        assert Adapter.is_sdk_available() in (True, False)


class TestDiscovery:
    def test_windows_indexes(self):
        cv2 = make_cv2({0: {}, 1: {"opened": False}, 2: {"init_error": True}, 3: {"reads": [(False, None)]}},
                       none_for={4})
        for i in range(5, 10):
            cv2.behaviours[i] = {"opened": False}
        with patch_cv2(cv2), mock.patch.object(ow.platform, "system", return_value="Windows"):
            found = Adapter.list_devices()
        assert [d.serial for d in found] == ["webcam-0"]
        assert found[0].extra["default_width"] == 6

    def test_linux_dev_nodes(self):
        cv2 = make_cv2({0: {}, 1: {"opened": False}})
        with patch_cv2(cv2), mock.patch.object(ow.platform, "system", return_value="Linux"), \
                mock.patch.object(ow.os, "listdir", return_value=["video1", "video0", "videoX", "null"]):
            found = Adapter.list_devices()
        assert [d.serial for d in found] == ["webcam-0"]

    def test_linux_without_dev(self):
        cv2 = make_cv2({i: {"opened": False} for i in range(4)})
        with patch_cv2(cv2), mock.patch.object(ow.platform, "system", return_value="Linux"), \
                mock.patch.object(ow.os, "listdir", side_effect=OSError("no /dev")):
            assert Adapter.list_devices() == []

    def test_no_sdk(self):
        with patch_cv2(None):
            assert Adapter.list_devices() == []
            with pytest.raises(SdkUnavailableError):
                Adapter().open_camera()


class TestOpenAndCapture:
    def test_resolve_target(self):
        assert Adapter(config={"device_path": "/dev/video2"})._resolve_target() == "/dev/video2"
        assert Adapter(config={"device_index": 3})._resolve_target() == 3
        assert Adapter(serial="webcam-5", config={"device_index": None})._resolve_target() == 5
        assert Adapter(serial="webcam-x", config={"device_index": None})._resolve_target() == 0

    def test_open_capture_close(self):
        cv2 = make_cv2({0: {"reads": [(True, BGR), RuntimeError("warmup"), (True, BGR)]}})
        cam = Adapter(config={"backend": "dshow"})
        with patch_cv2(cv2):
            frame = cam.capture_rgb()  # откроет камеру сам
            cam.open_camera()
        assert frame.rgb.shape == (4, 6, 3) and frame.metadata["backend"] == "dshow"
        assert (cam._actual_width, cam._actual_height, cam._actual_fps) == (640, 480, 0.0)
        cap = cam._cap
        cam.close_camera()
        cam.close_camera()
        assert cap.released

    def test_property_errors_fall_back_to_config(self):
        cv2 = make_cv2({0: {"set_error": True, "get_error": True}})
        cam = Adapter(config={"resolution": (320, 240), "fps": 15, "warmup_frames": 0})
        with patch_cv2(cv2), mock.patch.object(ow.platform, "system", return_value="Linux"):
            cam.open_camera()
        assert (cam._actual_width, cam._actual_height, cam._actual_fps) == (320, 240, 15.0)

    def test_open_failures(self):
        with patch_cv2(make_cv2({0: {"init_error": True}})), pytest.raises(CameraError):
            Adapter().open_camera()
        with patch_cv2(make_cv2({0: {"opened": False}})), pytest.raises(CameraError):
            Adapter().open_camera()

    @pytest.mark.parametrize("frame,shape", [
        (np.zeros((4, 6), dtype=np.uint8), (4, 6, 3)),
        (np.zeros((4, 6, 4), dtype=np.uint8), (4, 6, 3)),
    ])
    def test_gray_and_bgra(self, frame, shape):
        cam = Adapter(config={"warmup_frames": 0})
        with patch_cv2(make_cv2({0: {"reads": [(True, frame)]}})):
            assert cam.capture_rgb().rgb.shape == shape

    def test_bad_frames(self):
        for frame in (np.zeros((0,), dtype=np.uint8), np.zeros((4, 6, 2), dtype=np.uint8)):
            cam = Adapter(config={"warmup_frames": 0})
            with patch_cv2(make_cv2({0: {"reads": [(True, frame)]}})), pytest.raises(CameraError):
                cam.capture_rgb()

    def test_read_timeout_and_errors(self):
        cam = Adapter(config={"warmup_frames": 0, "read_timeout_s": 3})
        with patch_cv2(make_cv2({0: {"reads": [(False, None)]}})):
            cam.open_camera()
        with mock.patch.object(ow, "time", fast_time()), pytest.raises(CameraError, match="timeout"):
            cam._read_frame()
        cam._cap.reads = [OSError("unplugged")]
        with mock.patch.object(ow, "time", fast_time()), pytest.raises(CameraError, match="unplugged"):
            cam._read_frame()
        cam.close_camera()
        with pytest.raises(CameraNotConnectedError):
            cam._read_frame()

    def test_depth_not_supported(self):
        cam = Adapter()
        for method in (cam.capture_depth, cam.capture_point_map, cam.capture_point_cloud_raw):
            with pytest.raises(NotSupportedError):
                method()
