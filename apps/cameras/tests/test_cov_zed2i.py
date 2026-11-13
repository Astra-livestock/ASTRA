"""Адаптер ZED 2i на поддельном pyzed.sl: устройства, параметры, кадры и ошибки SDK."""
import sys
import types
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest

from apps.cameras.adapters import zed2i
from apps.cameras.adapters.base import CameraError, CameraNotConnectedError, SdkUnavailableError
from apps.cameras.adapters.zed2i import Zed2iCameraAdapter as Adapter

H, W = 3, 4


def _enum(*names):
    return SimpleNamespace(**{n: n for n in names})


def _xyzrgba():
    arr = np.zeros((H, W, 4), dtype=np.float32)
    arr[..., 2] = 1.5
    arr[0, 0, 2] = np.nan  # невалидная точка
    arr[..., 3] = np.array([0x00FF0000 | 0x0000FF], dtype=np.uint32).view(np.float32)[0]
    return arr


class Mat:
    def __init__(self):
        self.data = None

    def get_data(self):
        return self.data


class Camera:
    devices = []
    open_status = "SUCCESS"
    grab_status = "SUCCESS"
    empty = False

    def __init__(self):
        self.closed = False

    @classmethod
    def get_device_list(cls):
        if cls.devices is None:
            raise RuntimeError("usb")
        return cls.devices

    @staticmethod
    def get_sdk_version():
        return "4.1"

    def open(self, init):
        self.init = init
        return self.open_status

    def close(self):
        self.closed = True

    def grab(self, runtime):
        return self.grab_status

    def retrieve_image(self, mat, view):
        if self.empty:
            return
        mat.data = np.full((H, W, 4), 200, dtype=np.uint8)

    def retrieve_measure(self, mat, measure):
        if self.empty:
            mat.data = np.zeros((0,), dtype=np.float32) if measure == "XYZRGBA" else None
            return
        mat.data = _xyzrgba() if measure == "XYZRGBA" else np.ones((H, W), dtype=np.float32)

    def get_camera_information(self):
        calib = SimpleNamespace(fx=1, fy=1, cx=2, cy=2, image_size=SimpleNamespace(width=W, height=H),
                                disto=[0.0, 0.1])
        return SimpleNamespace(camera_configuration=SimpleNamespace(
            calibration_parameters=SimpleNamespace(left_cam=calib)))


class Init:
    def set_from_serial_number(self, serial):
        if serial == 13:
            raise RuntimeError("unknown serial")
        self.serial = serial


def make_sl(neural=True):
    sl = types.ModuleType("pyzed.sl")
    sl.RESOLUTION = _enum("HD2K", "HD1080", "HD720", "VGA")
    sl.DEPTH_MODE = _enum("PERFORMANCE", "QUALITY", "ULTRA", *(["NEURAL"] if neural else []))
    sl.UNIT = _enum("METER", "CENTIMETER", "MILLIMETER")
    sl.COORDINATE_SYSTEM = _enum("IMAGE", "RIGHT_HANDED_Y_UP", "RIGHT_HANDED_Z_UP")
    sl.ERROR_CODE = _enum("SUCCESS")
    sl.VIEW = _enum("LEFT", "DEPTH")
    sl.MEASURE = _enum("DEPTH", "XYZRGBA")
    camera_cls = type("Camera", (Camera,), {"devices": []})
    sl.Camera = camera_cls
    sl.InitParameters = Init
    sl.RuntimeParameters = lambda: object()
    sl.Mat = Mat
    return sl


@pytest.fixture
def sdk():
    patchers = []

    def install(**kw):
        sl = make_sl(**kw)
        pkg = types.ModuleType("pyzed")
        pkg.sl = sl
        p = mock.patch.dict(sys.modules, {"pyzed": pkg, "pyzed.sl": sl})
        p.start()
        patchers.append(p)
        return sl

    yield install
    for p in patchers:
        p.stop()


class TestDiscovery:
    def test_devices(self, sdk):
        sl = sdk()

        class BadFw:
            serial_number = 77
            camera_model = ""

            @property
            def camera_firmware_version(self):
                raise RuntimeError("fw")

        sl.Camera.devices = [SimpleNamespace(serial_number=1, camera_model="ZED2i",
                                             camera_firmware_version=1523), BadFw()]
        assert Adapter.is_sdk_available()
        found = Adapter.list_devices()
        assert [(d.serial, d.model_name, d.firmware_version) for d in found] == [
            ("1", "ZED2i", "1523"), ("77", "ZED", "")]
        sl.Camera.devices = None
        assert Adapter.list_devices() == []

    def test_without_sdk(self):
        with mock.patch.dict(sys.modules, {"pyzed": None, "pyzed.sl": None}):
            assert zed2i._try_import_pyzed() is None
            assert Adapter.list_devices() == []
            cam = Adapter()
            with pytest.raises(SdkUnavailableError):
                cam.open_camera()
            with pytest.raises(CameraNotConnectedError):
                cam.capture_rgb()


class TestCamera:
    def test_params_capture_close(self, sdk):
        sdk()
        cam = Adapter(serial="42", config={"resolution": "HD1080", "depth_mode": "NEURAL",
                                           "coordinate_units": "MILLIMETER",
                                           "coordinate_system": "RIGHT_HANDED_Z_UP"})
        cam.open_camera()
        cam.open_camera()
        init = cam._camera.init
        assert (init.camera_resolution, init.depth_mode, init.coordinate_units, init.serial) == (
            "HD1080", "NEURAL", "MILLIMETER", 42)
        rgb = cam.capture_rgb()
        assert rgb.rgb.shape == (H, W, 3) and rgb.intrinsics["fx"] == 1.0
        assert cam.capture_depth().depth.shape == (H, W)
        assert cam.capture_point_map().rgb.shape == (H, W, 3)
        cloud = cam.capture_point_cloud_raw()
        assert cloud.point_cloud.shape == (H * W - 1, 3)
        assert cloud.colors[0].tolist() == [255, 0, 255]
        sync = cam.capture_synchronized()
        assert sync.metadata["synchronized"] and sync.point_cloud.shape == (H * W - 1, 3)
        camera = cam._camera
        cam.close_camera()
        cam.close_camera()
        assert camera.closed and not cam._is_open

    def test_defaults_bad_serial_and_no_neural(self, sdk):
        sdk(neural=False)
        cam = Adapter(serial="13", config={"resolution": "8K", "depth_mode": "NEURAL"})
        cam.open_camera()
        assert cam._camera.init.camera_resolution == "HD720"
        assert cam._camera.init.depth_mode == "PERFORMANCE"
        with mock.patch.object(cam._camera, "get_camera_information", side_effect=RuntimeError("calib")):
            assert cam._intrinsics_from_calibration(None) == {}

    def test_open_and_grab_failures(self, sdk):
        sl = sdk()
        sl.Camera.open_status = "CAMERA_NOT_DETECTED"
        cam = Adapter()
        with pytest.raises(CameraError):
            cam.open_camera()
        assert "CAMERA_NOT_DETECTED" in cam._last_error
        sl.Camera.open_status = "SUCCESS"
        sl.Camera.grab_status = "END_OF_SVO"
        cam.open_camera()
        with pytest.raises(CameraError):
            cam.capture_rgb()

    def test_empty_data(self, sdk):
        sl = sdk()
        sl.Camera.empty = True
        cam = Adapter()
        cam.open_camera()
        for method in (cam.capture_rgb, cam.capture_point_map, cam.capture_point_cloud_raw):
            with pytest.raises(CameraError):
                method()
        with mock.patch.object(zed2i, "_try_import_pyzed", return_value=sl), \
                mock.patch("numpy.asarray", return_value=np.zeros((0,), dtype=np.float32)), \
                pytest.raises(CameraError):
            cam.capture_depth()
