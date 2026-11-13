"""
Zed2iCameraAdapter — обёртка над Stereolabs ZED SDK (pyzed).

ВАЖНО:
    1. ZED SDK устанавливается отдельно от pip — это бинарный пакет от Stereolabs
       (с CUDA-зависимостями). См. https://www.stereolabs.com/docs/installation.
    2. pyzed.sl импортируется лениво. Если SDK недоступен → SdkUnavailableError.
    3. Camera-agent контейнер с профилем `camera-agent-zed` использует
       официальный образ stereolabs/zed:VERSION-cuda... и доустанавливает
       Django-окружение поверх. См. docs/CAMERAS.md.
    4. ZED 2i требует USB 3.0 / GMSL2 и может требовать NVIDIA GPU с CUDA.
       В режиме без CUDA доступна только базовая работа с RGB и SVO,
       глубина считается на CPU (медленнее).

config:
    resolution: 'HD720' | 'HD1080' | 'HD2K' | 'VGA'.
    fps: 15 | 30 | 60 | 100 (зависит от разрешения).
    depth_mode: 'PERFORMANCE' | 'QUALITY' | 'ULTRA' | 'NEURAL'.
    coordinate_units: 'METER' | 'CENTIMETER' | 'MILLIMETER'.
    coordinate_system: 'IMAGE' | 'RIGHT_HANDED_Y_UP'.
"""
from __future__ import annotations

import contextlib
from datetime import UTC, datetime

from django.utils.translation import gettext

from .base import (
    BaseCameraAdapter,
    CameraError,
    CameraNotConnectedError,
    DeviceInfo,
    Frame,
    SdkUnavailableError,
)


def _try_import_pyzed():
    try:
        import pyzed.sl as sl
        return sl
    except Exception:
        return None


class Zed2iCameraAdapter(BaseCameraAdapter):
    """Адаптер для ZED 2i. Использует pyzed.sl."""

    KIND = "zed_2i"

    DEFAULT_CONFIG = {
        "resolution": "HD720",
        "fps": 15,
        "depth_mode": "PERFORMANCE",
        "coordinate_units": "METER",
        "coordinate_system": "IMAGE",
        "min_depth_m": 0.3,
        "max_depth_m": 20.0,
    }

    def __init__(self, serial: str = "", config: dict | None = None):
        super().__init__(serial=serial, config={**self.DEFAULT_CONFIG, **(config or {})})
        self._camera = None  # sl.Camera
        self._runtime = None  # sl.RuntimeParameters

    @classmethod
    def is_sdk_available(cls) -> bool:
        return _try_import_pyzed() is not None

    @classmethod
    def list_devices(cls) -> list[DeviceInfo]:
        sl = _try_import_pyzed()
        if sl is None:
            return []
        devices: list[DeviceInfo] = []
        try:
            for dev in sl.Camera.get_device_list():
                serial = str(getattr(dev, "serial_number", "")) or ""
                model = str(getattr(dev, "camera_model", ""))
                fw = ""
                with contextlib.suppress(Exception):
                    fw = str(getattr(dev, "camera_firmware_version", ""))
                devices.append(
                    DeviceInfo(
                        serial=serial,
                        kind=cls.KIND,
                        model_name=model or "ZED",
                        sdk_version=str(getattr(sl.Camera, "get_sdk_version", lambda: "")() or ""),
                        firmware_version=fw,
                        supports_rgb=True,
                        supports_depth=True,
                        supports_point_cloud=True,
                        supports_imu=True,
                    )
                )
        except Exception:
            return []
        return devices

    # ---------------------------------------------------------------
    # lifecycle
    # ---------------------------------------------------------------
    def _build_init_params(self, sl):
        init = sl.InitParameters()
        res_map = {
            "HD2K": sl.RESOLUTION.HD2K,
            "HD1080": sl.RESOLUTION.HD1080,
            "HD720": sl.RESOLUTION.HD720,
            "VGA": sl.RESOLUTION.VGA,
        }
        init.camera_resolution = res_map.get(self.config["resolution"], sl.RESOLUTION.HD720)
        init.camera_fps = int(self.config["fps"])

        depth_map = {
            "PERFORMANCE": sl.DEPTH_MODE.PERFORMANCE,
            "QUALITY": sl.DEPTH_MODE.QUALITY,
            "ULTRA": sl.DEPTH_MODE.ULTRA,
        }
        with contextlib.suppress(Exception):
            depth_map["NEURAL"] = sl.DEPTH_MODE.NEURAL
        init.depth_mode = depth_map.get(self.config["depth_mode"], sl.DEPTH_MODE.PERFORMANCE)

        units_map = {
            "METER": sl.UNIT.METER,
            "CENTIMETER": sl.UNIT.CENTIMETER,
            "MILLIMETER": sl.UNIT.MILLIMETER,
        }
        init.coordinate_units = units_map.get(self.config["coordinate_units"], sl.UNIT.METER)

        cs_map = {
            "IMAGE": sl.COORDINATE_SYSTEM.IMAGE,
            "RIGHT_HANDED_Y_UP": sl.COORDINATE_SYSTEM.RIGHT_HANDED_Y_UP,
            "RIGHT_HANDED_Z_UP": sl.COORDINATE_SYSTEM.RIGHT_HANDED_Z_UP,
        }
        init.coordinate_system = cs_map.get(self.config["coordinate_system"], sl.COORDINATE_SYSTEM.IMAGE)
        init.depth_minimum_distance = float(self.config["min_depth_m"])
        init.depth_maximum_distance = float(self.config["max_depth_m"])
        if self.serial:
            with contextlib.suppress(Exception):
                init.set_from_serial_number(int(self.serial))
        return init

    def open_camera(self) -> None:
        if self._is_open:
            return
        sl = _try_import_pyzed()
        if sl is None:
            raise SdkUnavailableError(
                gettext("pyzed.sl не установлен. Установите ZED SDK от Stereolabs и Python wrapper "
                "(см. https://www.stereolabs.com/docs/installation, docs/CAMERAS.md).")
            )
        cam = sl.Camera()
        init = self._build_init_params(sl)
        status = cam.open(init)
        if status != sl.ERROR_CODE.SUCCESS:
            self._last_error = f"ZED open failed: {status}"
            raise CameraError(self._last_error)
        self._camera = cam
        self._runtime = sl.RuntimeParameters()
        self._is_open = True
        self._last_error = ""

    def close_camera(self) -> None:
        if not self._is_open:
            return
        try:
            if self._camera is not None:
                self._camera.close()
        finally:
            self._camera = None
            self._runtime = None
            self._is_open = False

    # ---------------------------------------------------------------
    # captures
    # ---------------------------------------------------------------
    def _grab(self):
        sl = _try_import_pyzed()
        if sl is None or self._camera is None:
            raise CameraNotConnectedError("ZED camera not opened.")
        status = self._camera.grab(self._runtime)
        if status != sl.ERROR_CODE.SUCCESS:
            raise CameraError(f"ZED grab failed: {status}")
        return sl

    def _intrinsics_from_calibration(self, sl) -> dict:
        try:
            info = self._camera.get_camera_information()
            calib = info.camera_configuration.calibration_parameters.left_cam
            return {
                "fx": float(calib.fx), "fy": float(calib.fy),
                "cx": float(calib.cx), "cy": float(calib.cy),
                "width": int(calib.image_size.width),
                "height": int(calib.image_size.height),
                "disto": [float(c) for c in calib.disto],
            }
        except Exception:
            return {}

    def capture_rgb(self) -> Frame:
        import numpy as np
        sl = self._grab()
        mat = sl.Mat()
        self._camera.retrieve_image(mat, sl.VIEW.LEFT)
        # ZED возвращает BGRA8.
        data = mat.get_data()
        if data is None:
            raise CameraError("ZED RGB empty.")
        bgr = np.asarray(data)[..., :3]
        rgb = bgr[:, :, ::-1].copy()
        return Frame(
            rgb=rgb,
            timestamp=datetime.now(UTC).isoformat(),
            intrinsics=self._intrinsics_from_calibration(sl),
            metadata={"adapter": "zed_2i", "serial": self.serial},
            is_mock=False,
        )

    def capture_depth(self) -> Frame:
        import numpy as np
        sl = self._grab()
        mat = sl.Mat()
        self._camera.retrieve_measure(mat, sl.MEASURE.DEPTH)
        depth = np.asarray(mat.get_data(), dtype="float32")
        if depth is None or depth.size == 0:
            raise CameraError("ZED depth empty.")
        # ZED возвращает в выбранных единицах (мы установили METER).
        return Frame(
            depth=depth,
            timestamp=datetime.now(UTC).isoformat(),
            intrinsics=self._intrinsics_from_calibration(sl),
            metadata={"adapter": "zed_2i", "serial": self.serial, "depth_units_m": 1.0},
            is_mock=False,
        )

    def capture_point_map(self) -> Frame:
        """ZED имеет нативный depth-view → RGBA. Используем его."""
        import numpy as np
        sl = self._grab()
        mat = sl.Mat()
        self._camera.retrieve_image(mat, sl.VIEW.DEPTH)
        data = mat.get_data()
        if data is None:
            raise CameraError("ZED depth view empty.")
        bgra = np.asarray(data)
        rgb = bgra[:, :, [2, 1, 0]].copy()
        return Frame(
            rgb=rgb,
            timestamp=datetime.now(UTC).isoformat(),
            intrinsics=self._intrinsics_from_calibration(sl),
            metadata={"adapter": "zed_2i", "serial": self.serial, "kind": "point_map"},
            is_mock=False,
        )

    def capture_point_cloud_raw(self) -> Frame:
        """Сырое облако через retrieve_measure(XYZRGBA)."""
        import numpy as np
        sl = self._grab()
        mat = sl.Mat()
        self._camera.retrieve_measure(mat, sl.MEASURE.XYZRGBA)
        data = mat.get_data()
        if data is None or data.size == 0:
            raise CameraError("ZED point cloud empty.")
        arr = np.asarray(data)  # (H, W, 4): xyz + packed RGBA float
        h, w = arr.shape[:2]
        points = arr[..., :3].reshape(-1, 3).astype("float32")
        # 4-й канал — RGBA, упакованный в float32. Декодируем.
        rgba_packed = arr[..., 3].reshape(-1).view("uint32")
        r = (rgba_packed & 0xFF).astype("uint8")
        g = ((rgba_packed >> 8) & 0xFF).astype("uint8")
        b = ((rgba_packed >> 16) & 0xFF).astype("uint8")
        colors = np.stack([r, g, b], axis=-1)

        valid = np.isfinite(points).all(axis=1) & (points[:, 2] > 0)
        points = points[valid]
        colors = colors[valid]

        return Frame(
            point_cloud=points,
            colors=colors,
            timestamp=datetime.now(UTC).isoformat(),
            intrinsics=self._intrinsics_from_calibration(sl),
            metadata={
                "adapter": "zed_2i", "serial": self.serial,
                "num_points": int(points.shape[0]),
                "frame_size": [int(w), int(h)],
            },
            is_mock=False,
        )

    def capture_synchronized(self) -> Frame:
        import numpy as np
        sl = self._grab()

        rgb_mat = sl.Mat()
        depth_mat = sl.Mat()
        xyz_mat = sl.Mat()
        self._camera.retrieve_image(rgb_mat, sl.VIEW.LEFT)
        self._camera.retrieve_measure(depth_mat, sl.MEASURE.DEPTH)
        self._camera.retrieve_measure(xyz_mat, sl.MEASURE.XYZRGBA)

        bgra = np.asarray(rgb_mat.get_data())[..., :3]
        rgb = bgra[:, :, ::-1].copy()
        depth = np.asarray(depth_mat.get_data(), dtype="float32")

        xyz_arr = np.asarray(xyz_mat.get_data())
        h, w = xyz_arr.shape[:2]
        points = xyz_arr[..., :3].reshape(-1, 3).astype("float32")
        rgba_packed = xyz_arr[..., 3].reshape(-1).view("uint32")
        r = (rgba_packed & 0xFF).astype("uint8")
        g = ((rgba_packed >> 8) & 0xFF).astype("uint8")
        b = ((rgba_packed >> 16) & 0xFF).astype("uint8")
        colors = np.stack([r, g, b], axis=-1)
        valid = np.isfinite(points).all(axis=1) & (points[:, 2] > 0)
        points = points[valid]
        colors = colors[valid]

        return Frame(
            rgb=rgb,
            depth=depth,
            point_cloud=points,
            colors=colors,
            timestamp=datetime.now(UTC).isoformat(),
            intrinsics=self._intrinsics_from_calibration(sl),
            metadata={"adapter": "zed_2i", "serial": self.serial, "synchronized": True},
            is_mock=False,
        )
