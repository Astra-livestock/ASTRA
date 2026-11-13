"""RTSP-адаптер на поддельном cv2: попытки подключения, переподключение при чтении, форматы кадров."""
import os
from unittest import mock

import numpy as np
import pytest

from apps.cameras.adapters import rtsp
from apps.cameras.adapters.base import (
    CameraError,
    CameraNotConnectedError,
    NotSupportedError,
    SdkUnavailableError,
)
from apps.cameras.adapters.rtsp import RTSPCameraAdapter as Adapter
from apps.cameras.tests.test_cov_opencv_webcam import BGR, fast_time, make_cv2

URL = "rtsp://admin:secret@10.0.0.5:554/stream"


@pytest.fixture(autouse=True)
def clean_env():
    with mock.patch.dict(os.environ, {}):
        yield


@pytest.fixture(autouse=True)
def no_sleep():
    with mock.patch.object(rtsp, "time", fast_time()):
        yield


def adapter(behaviour=None, **config):
    cv2 = make_cv2({URL: behaviour or {}})
    cv2.CAP_FFMPEG = 1900
    cam = Adapter(config={"url": URL, "reconnect_attempts": 2, "open_timeout_s": 3, "read_timeout_s": 3,
                          **config})
    return cam, mock.patch.object(rtsp, "_try_import_cv2", return_value=cv2)


class TestHelpers:
    def test_mask_password(self):
        assert rtsp._safe_url_for_log(URL) == "rtsp://admin:***@10.0.0.5:554/stream"
        assert rtsp._safe_url_for_log("rtsp://cam/stream") == "rtsp://cam/stream"

    def test_scheme_allowlist(self):
        rtsp._validate_source_url(URL)
        for bad in ("file:///etc/passwd", "concat:a|b", ""):
            with pytest.raises(CameraError):
                rtsp._validate_source_url(bad)

    def test_ffmpeg_options(self):
        rtsp._apply_ffmpeg_options(None, {"fflags": "nobuffer"}, "udp")
        assert os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"].startswith("rtsp_transport;udp|")
        assert os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"].endswith("fflags;nobuffer")

    def test_import_and_discovery(self):
        with mock.patch.dict("sys.modules", {"cv2": None}):
            assert rtsp._try_import_cv2() is None
            assert not Adapter.is_sdk_available()
        with mock.patch.dict("sys.modules", {"cv2": object()}):
            assert rtsp._try_import_cv2() is not None
        assert Adapter.list_devices() == []


class TestOpen:
    def test_open_capture_close(self):
        cam, patch = adapter({"reads": [RuntimeError("hiccup"), (False, None), (True, BGR)]}, open_timeout_s=10)
        with patch:
            frame = cam.capture_rgb()
            cam.open_camera()
        assert frame.metadata["url_masked"].endswith("***@10.0.0.5:554/stream")
        assert (cam._actual_width, cam._actual_height, cam._connect_attempts) == (640, 480, 1)
        cam.close_camera()
        cam.close_camera()

    def test_props_fallback_to_frame(self):
        cam, patch = adapter({"get_error": True})
        with patch:
            cam.open_camera()
        assert (cam._actual_width, cam._actual_height) == (6, 4)

    def test_all_attempts_fail(self):
        cam, patch = adapter({"opened": False})
        with patch, pytest.raises(CameraError, match="2"):
            cam.open_camera()
        assert "isOpened" in cam._last_error

    def test_no_first_frame(self):
        cam, patch = adapter({"reads": [(False, None)]})
        with patch, pytest.raises(CameraError):
            cam.open_camera()

    def test_init_error_and_missing_url(self):
        cam, patch = adapter({"init_error": True})
        with patch, pytest.raises(CameraError, match="init failed"):
            cam.open_camera()
        cam, patch = adapter(url="")
        with patch, pytest.raises(CameraError):
            cam.open_camera()

    def test_unknown_error_message(self):
        cam, patch = adapter(reconnect_attempts=1)
        with patch, mock.patch.object(Adapter, "_build_cap", side_effect=CameraError("")), \
                mock.patch.object(rtsp, "range", return_value=[], create=True):
            with pytest.raises(CameraError, match="unknown"):
                cam.open_camera()

    def test_no_sdk(self):
        with mock.patch.object(rtsp, "_try_import_cv2", return_value=None), pytest.raises(SdkUnavailableError):
            Adapter(config={"url": URL}).open_camera()


class TestRead:
    def _opened(self, reads):
        cam, patch = adapter({"reads": [(True, BGR)]})
        with patch:
            cam.open_camera()
        cam._cap.reads = reads
        return cam, patch

    def test_reconnect_succeeds(self):
        cam, patch = self._opened([(False, None)])
        with patch, mock.patch.object(Adapter, "open_camera", autospec=True) as reopen:
            def do_open(self):
                self._cap = mock.Mock(read=mock.Mock(return_value=(True, BGR)))
                self._is_open = True

            reopen.side_effect = do_open
            assert cam._read_frame() is BGR

    def test_reconnect_fails(self):
        cam, patch = self._opened([OSError("reset by peer")])
        with patch, mock.patch.object(Adapter, "open_camera", side_effect=CameraError("down")), \
                pytest.raises(CameraError, match="down"):
            cam._read_frame()

    def test_timeout_without_error(self):
        cam, patch = self._opened([(False, None)])

        def reopen(self):
            self._cap = None

        with patch, mock.patch.object(Adapter, "open_camera", autospec=True, side_effect=reopen), \
                pytest.raises(CameraError, match="timeout"):
            cam._read_frame()

    def test_not_opened(self):
        with pytest.raises(CameraNotConnectedError):
            Adapter(config={"url": URL})._read_frame()

    @pytest.mark.parametrize("frame,ok", [
        (np.zeros((4, 6, 4), dtype=np.uint8), True),
        (np.zeros((4, 6), dtype=np.uint8), True),
        (np.zeros((4, 6, 2), dtype=np.uint8), False),
        (np.zeros((0,), dtype=np.uint8), False),
    ])
    def test_frame_shapes(self, frame, ok):
        cam, patch = self._opened([(True, frame)])
        with patch:
            if ok:
                assert cam.capture_rgb().rgb.shape == (4, 6, 3)
            else:
                with pytest.raises(CameraError):
                    cam.capture_rgb()

    def test_depth_not_supported(self):
        cam = Adapter()
        for method in (cam.capture_depth, cam.capture_point_map, cam.capture_point_cloud_raw):
            with pytest.raises(NotSupportedError):
                method()
