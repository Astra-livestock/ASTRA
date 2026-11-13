"""
Адаптер RealSense D4xx на поддельном pyrealsense2: устройства, запуск
конвейера, кадры RGB/глубины/облака точек и ветки ошибок SDK.
"""
import sys
import types
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest

from apps.cameras.adapters import realsense
from apps.cameras.adapters.base import CameraError, CameraNotConnectedError, SdkUnavailableError
from apps.cameras.adapters.realsense import RealSenseD435CameraAdapter as Adapter

H, W = 4, 6


class VideoFrame:
    def __init__(self, data, intrinsics=True):
        self._data = data
        intr = SimpleNamespace(fx=1, fy=1, ppx=2, ppy=2, width=W, height=H, model="brown", coeffs=[0, 0])
        if intrinsics:
            self.profile = SimpleNamespace(as_video_stream_profile=lambda: SimpleNamespace(intrinsics=intr))

    def get_data(self):
        return self._data


class Frames:
    def __init__(self, color=True, depth=True, depth_value=1000):
        bgr = np.zeros((H, W, 3), dtype=np.uint8)
        bgr[..., 0] = 255  # синий в BGR
        self.color = VideoFrame(bgr) if color else None
        self.depth = VideoFrame(np.full((H, W), depth_value, dtype=np.uint16)) if depth else None

    def get_color_frame(self):
        return self.color

    def get_depth_frame(self):
        return self.depth


class Points:
    def get_vertices(self, dims):
        return np.array([[0, 0, 1.0], [0, 0, 0.0], [1, 1, 2.0]], dtype=np.float32)

    def get_texture_coordinates(self, dims):
        return np.array([[0.1, 0.1], [0.5, 0.5], [0.9, 0.9]], dtype=np.float32)


class Pipeline:
    def __init__(self, rs):
        self.rs = rs
        self.waits = 0

    def start(self, cfg):
        if self.rs.start_error:
            raise RuntimeError("USB busy")
        sensor = mock.Mock(get_depth_scale=mock.Mock(return_value=0.001),
                           set_option=mock.Mock(side_effect=RuntimeError("ro")))

        def first_depth_sensor():
            if self.rs.no_sensor:
                raise RuntimeError("no depth sensor")
            return sensor

        return SimpleNamespace(get_device=lambda: SimpleNamespace(first_depth_sensor=first_depth_sensor))

    def wait_for_frames(self, timeout_ms):
        self.waits += 1
        if self.rs.warmup_error and self.waits == 1:
            raise RuntimeError("timeout")
        return self.rs.frames

    def stop(self):
        self.rs.stopped = True


def make_rs(devices=(), **opts):
    rs = types.ModuleType("pyrealsense2")
    rs.__version__ = "2.55.1"
    rs.camera_info = SimpleNamespace(serial_number="sn", name="name", firmware_version="fw")
    rs.stream = SimpleNamespace(color="color", depth="depth", accel="accel", gyro="gyro")
    rs.format = SimpleNamespace(bgr8="bgr8", z16="z16", motion_xyz32f="xyz")
    rs.option = SimpleNamespace(laser_power="laser")
    rs.start_error = opts.get("start_error", False)
    rs.no_sensor = opts.get("no_sensor", False)
    rs.warmup_error = opts.get("warmup_error", False)
    rs.frames = opts.get("frames", Frames())
    rs.stopped = False
    cfg = mock.Mock()
    if opts.get("imu_error"):
        cfg.enable_stream.side_effect = [None, None, RuntimeError("no imu")]
    rs.config = lambda: cfg
    rs.cfg = cfg
    rs.pipeline = lambda: Pipeline(rs)
    if opts.get("align_error"):
        rs.align = mock.Mock(side_effect=RuntimeError("align"))
    else:
        rs.align = lambda to: SimpleNamespace(process=lambda frames: frames)
    rs.pointcloud = lambda: SimpleNamespace(map_to=lambda c: None, calculate=lambda d: Points())
    ctx_devices = list(devices)
    rs.context = lambda: SimpleNamespace(query_devices=lambda: ctx_devices)
    return rs


def device(name, fw_error=False):
    info = {"sn": "SN-" + name, "name": name, "fw": "5.1"}

    def get_info(key):
        if key == "fw" and fw_error:
            raise RuntimeError("fw")
        return info[key]

    return SimpleNamespace(get_info=get_info)


@pytest.fixture
def sdk():
    def install(**kw):
        rs = make_rs(**kw)
        patcher = mock.patch.dict(sys.modules, {"pyrealsense2": rs})
        patcher.start()
        install.patchers.append(patcher)
        return rs

    install.patchers = []
    yield install
    for p in install.patchers:
        p.stop()


class TestDiscovery:
    def test_kinds_by_name(self, sdk):
        sdk(devices=[device("Intel RealSense D435I"), device("Intel RealSense D455"),
                     device("Intel RealSense D435", fw_error=True), device("Other")])
        assert Adapter.is_sdk_available()
        found = Adapter.list_devices()
        assert [d.kind for d in found] == ["realsense_d435i", "realsense_d455", "realsense_d435",
                                           "realsense_d435"]
        assert found[0].supports_imu and not found[2].supports_imu
        assert found[2].firmware_version == ""

    def test_context_failure(self, sdk):
        rs = sdk()
        rs.context = mock.Mock(side_effect=RuntimeError("no usb"))
        assert Adapter.list_devices() == []


class TestLifecycle:
    def test_open_capture_close(self, sdk):
        rs = sdk(imu_error=True)
        cam = Adapter(serial="SN-1", config={"enable_imu": True})
        cam.open_camera()
        cam.open_camera()  # повторно — без эффекта
        assert cam._depth_scale == 0.001 and cam._align is not None
        rgb = cam.capture_rgb()
        assert rgb.rgb[0, 0].tolist() == [0, 0, 255] and rgb.intrinsics["fx"] == 1.0
        depth = cam.capture_depth()
        assert depth.depth[0, 0] == pytest.approx(1.0)
        pmap = cam.capture_point_map()
        assert pmap.rgb.shape == (H, W, 3)
        cloud = cam.capture_point_cloud_raw()
        assert cloud.point_cloud.shape == (2, 3) and cloud.colors.shape == (2, 3)
        sync = cam.capture_synchronized()
        assert sync.metadata["synchronized"] and sync.point_cloud.shape == (2, 3)
        cam.close_camera()
        cam.close_camera()
        assert rs.stopped and not cam._is_open

    def test_depth_alignment_and_fallbacks(self, sdk):
        sdk(no_sensor=True, warmup_error=True, align_error=True)
        cam = Adapter(config={"align_to": "depth", "enable_imu": True})
        cam.open_camera()
        assert cam._depth_scale == 0.001 and cam._align is None
        assert cam.capture_rgb().rgb is not None

    def test_start_failure(self, sdk):
        sdk(start_error=True)
        cam = Adapter()
        with pytest.raises(CameraError):
            cam.open_camera()
        assert "USB busy" in cam._last_error

    def test_without_sdk(self):
        with mock.patch.object(realsense, "_try_import_pyrealsense", return_value=None):
            cam = Adapter()
            assert Adapter.list_devices() == []
            with pytest.raises(SdkUnavailableError):
                cam.open_camera()
            with pytest.raises(CameraNotConnectedError):
                cam.capture_rgb()
            assert cam._intrinsics_from_frame(object()) == {}
            for method in (cam.capture_point_cloud_raw, cam.capture_synchronized):
                with pytest.raises(SdkUnavailableError):
                    method()

    def test_import_failure(self):
        with mock.patch.dict(sys.modules, {"pyrealsense2": None}):
            assert realsense._try_import_pyrealsense() is None


class TestFrameErrors:
    def _open(self, sdk, frames):
        sdk(frames=frames)
        cam = Adapter()
        cam.open_camera()
        return cam

    def test_missing_color_and_depth(self, sdk):
        cam = self._open(sdk, Frames(color=False, depth=False))
        for method in (cam.capture_rgb, cam.capture_depth, cam.capture_point_cloud_raw,
                       cam.capture_synchronized):
            with pytest.raises(CameraError):
                method()

    def test_cloud_without_color(self, sdk):
        cam = self._open(sdk, Frames(color=False))
        assert cam.capture_point_cloud_raw().colors is None

    def test_point_map_edge_cases(self, sdk):
        cam = self._open(sdk, Frames(depth_value=0))
        assert cam.capture_point_map().rgb.shape == (H, W, 3)
        with mock.patch.object(cam, "capture_depth", return_value=SimpleNamespace(depth=None)), \
                pytest.raises(CameraError):
            cam.capture_point_map()

    def test_intrinsics_error(self, sdk):
        cam = self._open(sdk, Frames())
        assert cam._intrinsics_from_frame(VideoFrame(None, intrinsics=False)) == {}
