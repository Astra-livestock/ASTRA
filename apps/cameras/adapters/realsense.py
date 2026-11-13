"""
RealSenseD435Adapter — обёртка над pyrealsense2 (librealsense).

ВАЖНО: pyrealsense2 не устанавливается автоматически в основном Docker-образе
(тяжёлая бинарная зависимость + требует доступ к USB). Адаптер импортирует SDK
лениво. Если SDK недоступен → list_devices() возвращает [], is_sdk_available()
возвращает False, попытка open_camera() бросает SdkUnavailableError.

Camera-agent контейнер (профиль `camera-agent` в docker-compose.yml) ставит
pyrealsense2 поверх базового образа.

Поддерживается семейство D4xx: D435, D435i, D455. Различаются только полем
kind и поведением IMU (D435i имеет акселерометр+гироскоп).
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


# Ленивый импорт SDK — модуль сам по себе должен импортироваться без librealsense.
def _try_import_pyrealsense():
    try:
        import pyrealsense2 as rs
        return rs
    except Exception:
        return None


class RealSenseD435CameraAdapter(BaseCameraAdapter):
    """
    Адаптер для Intel RealSense D4xx (D435 / D435i / D455).

    config:
        resolution_color: tuple (W, H) — дефолт (1280, 720).
        resolution_depth: tuple (W, H) — дефолт (1280, 720).
        fps: int — дефолт 15.
        enable_imu: bool — попытаться включить IMU (D435i).
        align_to: 'color' | 'depth' — куда выровнять.
        laser_power: 0..360, мощность IR-проектора.

    Реально-аппаратное тестирование документировано в docs/CAMERAS.md.
    """

    KIND = "realsense_d435"

    DEFAULT_CONFIG = {
        "resolution_color": (1280, 720),
        "resolution_depth": (1280, 720),
        "fps": 15,
        "enable_imu": False,
        "align_to": "color",
        "laser_power": 150,
    }

    def __init__(self, serial: str = "", config: dict | None = None):
        super().__init__(serial=serial, config={**self.DEFAULT_CONFIG, **(config or {})})
        self._pipeline = None  # rs.pipeline
        self._profile = None
        self._align = None
        self._depth_scale = 1.0  # meters per depth unit

    # ---------------------------------------------------------------
    # discovery
    # ---------------------------------------------------------------
    @classmethod
    def is_sdk_available(cls) -> bool:
        return _try_import_pyrealsense() is not None

    @classmethod
    def list_devices(cls) -> list[DeviceInfo]:
        rs = _try_import_pyrealsense()
        if rs is None:
            return []
        try:
            ctx = rs.context()
            devices = []
            for dev in ctx.query_devices():
                serial = dev.get_info(rs.camera_info.serial_number)
                name = dev.get_info(rs.camera_info.name)
                fw = ""
                with contextlib.suppress(Exception):
                    fw = dev.get_info(rs.camera_info.firmware_version)
                # Различаем D435 / D435i / D455 по имени.
                kind = cls.KIND
                lower = name.lower()
                if "d435i" in lower:
                    kind = "realsense_d435i"
                elif "d455" in lower:
                    kind = "realsense_d455"
                elif "d435" in lower:
                    kind = "realsense_d435"

                has_imu = "d435i" in lower or "d455" in lower
                devices.append(
                    DeviceInfo(
                        serial=serial,
                        kind=kind,
                        model_name=name,
                        sdk_version=rs.__version__,
                        firmware_version=fw,
                        supports_rgb=True,
                        supports_depth=True,
                        supports_point_cloud=True,
                        supports_imu=has_imu,
                    )
                )
            return devices
        except Exception:
            # SDK есть, но устройств нет / нет доступа — возвращаем пусто.
            return []

    # ---------------------------------------------------------------
    # lifecycle
    # ---------------------------------------------------------------
    def open_camera(self) -> None:
        if self._is_open:
            return
        rs = _try_import_pyrealsense()
        if rs is None:
            raise SdkUnavailableError(
                gettext("pyrealsense2 не установлен. Запустите camera-agent контейнер с "
                "профилем `camera-agent` (Docker), либо установите "
                "pyrealsense2 локально (см. docs/CAMERAS.md).")
            )
        cfg = rs.config()
        if self.serial:
            cfg.enable_device(self.serial)
        cw, ch = self.config["resolution_color"]
        dw, dh = self.config["resolution_depth"]
        fps = int(self.config["fps"])
        cfg.enable_stream(rs.stream.color, cw, ch, rs.format.bgr8, fps)
        cfg.enable_stream(rs.stream.depth, dw, dh, rs.format.z16, fps)
        if self.config.get("enable_imu"):
            with contextlib.suppress(Exception):
                cfg.enable_stream(rs.stream.accel, rs.format.motion_xyz32f, 63)
                cfg.enable_stream(rs.stream.gyro, rs.format.motion_xyz32f, 200)
        self._pipeline = rs.pipeline()
        try:
            self._profile = self._pipeline.start(cfg)
        except Exception as exc:
            self._last_error = str(exc)
            raise CameraError(f"RealSense start failed: {exc}") from exc

        # depth scale (meters/unit, обычно 0.001 для D4xx).
        try:
            depth_sensor = self._profile.get_device().first_depth_sensor()
            self._depth_scale = float(depth_sensor.get_depth_scale())
            if self.config.get("laser_power") is not None:
                with contextlib.suppress(Exception):
                    depth_sensor.set_option(rs.option.laser_power, float(self.config["laser_power"]))
        except Exception:
            self._depth_scale = 0.001

        # alignment
        try:
            align_to = (
                rs.stream.color if self.config.get("align_to", "color") == "color"
                else rs.stream.depth
            )
            self._align = rs.align(align_to)
        except Exception:
            self._align = None

        # Прогрев auto-exposure.
        for _ in range(5):
            try:
                self._pipeline.wait_for_frames(timeout_ms=2000)
            except Exception:
                break
        self._is_open = True
        self._last_error = ""

    def close_camera(self) -> None:
        if not self._is_open:
            return
        try:
            if self._pipeline:
                self._pipeline.stop()
        finally:
            self._pipeline = None
            self._profile = None
            self._align = None
            self._is_open = False

    # ---------------------------------------------------------------
    # captures
    # ---------------------------------------------------------------
    def _wait_for_aligned(self, timeout_ms: int = 5000):
        rs = _try_import_pyrealsense()
        if rs is None or not self._is_open:
            raise CameraNotConnectedError("RealSense pipeline not started.")
        frames = self._pipeline.wait_for_frames(timeout_ms=timeout_ms)
        if self._align is not None:
            frames = self._align.process(frames)
        return frames

    def _intrinsics_from_frame(self, frame) -> dict:
        rs = _try_import_pyrealsense()
        if rs is None:
            return {}
        try:
            intr = frame.profile.as_video_stream_profile().intrinsics
            return {
                "fx": float(intr.fx), "fy": float(intr.fy),
                "cx": float(intr.ppx), "cy": float(intr.ppy),
                "width": int(intr.width), "height": int(intr.height),
                "model": str(intr.model),
                "coeffs": [float(c) for c in intr.coeffs],
                "depth_units_m": self._depth_scale,
            }
        except Exception:
            return {}

    def capture_rgb(self) -> Frame:
        import numpy as np

        frames = self._wait_for_aligned()
        color = frames.get_color_frame()
        if not color:
            raise CameraError("No color frame from RealSense.")
        img_bgr = np.asanyarray(color.get_data())
        rgb = img_bgr[:, :, ::-1].copy()  # BGR → RGB
        return Frame(
            rgb=rgb,
            timestamp=datetime.now(UTC).isoformat(),
            intrinsics=self._intrinsics_from_frame(color),
            metadata={"adapter": "realsense", "serial": self.serial},
            is_mock=False,
        )

    def capture_depth(self) -> Frame:
        import numpy as np

        frames = self._wait_for_aligned()
        d = frames.get_depth_frame()
        if not d:
            raise CameraError("No depth frame from RealSense.")
        raw = np.asanyarray(d.get_data())  # uint16
        depth_m = raw.astype("float32") * self._depth_scale
        return Frame(
            depth=depth_m,
            timestamp=datetime.now(UTC).isoformat(),
            intrinsics=self._intrinsics_from_frame(d),
            metadata={
                "adapter": "realsense", "serial": self.serial,
                "depth_units_m": self._depth_scale,
                "raw_unit": "uint16",
            },
            is_mock=False,
        )

    def capture_point_map(self) -> Frame:
        """Визуализация глубины (через depth → jet colormap)."""
        import numpy as np

        d_frame = self.capture_depth()
        depth = d_frame.depth
        if depth is None:
            raise CameraError("Empty depth for point_map.")
        valid = depth > 0
        if not valid.any():
            d_norm = np.zeros_like(depth, dtype=np.float32)
        else:
            mn, mx = float(depth[valid].min()), float(depth[valid].max())
            rng = max(1e-6, mx - mn)
            d_norm = np.where(valid, (depth - mn) / rng, 0.0)
        r = (d_norm * 255).astype("uint8")
        g = ((1.0 - np.abs(d_norm - 0.5) * 2.0) * 255).clip(0, 255).astype("uint8")
        b = ((1.0 - d_norm) * 255).astype("uint8")
        rgb = np.stack([r, g, b], axis=-1)
        return Frame(
            rgb=rgb,
            depth=depth,
            timestamp=d_frame.timestamp,
            intrinsics=d_frame.intrinsics,
            metadata={**d_frame.metadata, "kind": "point_map"},
            is_mock=False,
        )

    def capture_point_cloud_raw(self) -> Frame:
        """Сырое облако точек через pyrealsense2.pointcloud.calculate."""
        rs = _try_import_pyrealsense()
        if rs is None:
            raise SdkUnavailableError(gettext("pyrealsense2 не доступен."))
        import numpy as np

        frames = self._wait_for_aligned()
        depth = frames.get_depth_frame()
        color = frames.get_color_frame()
        if not depth:
            raise CameraError("No depth frame for point cloud.")
        pc = rs.pointcloud()
        if color:
            pc.map_to(color)
        points_obj = pc.calculate(depth)
        verts = np.asanyarray(points_obj.get_vertices(dims=2))  # (N, 3) float32
        # Отфильтровать z<=0 (невалидные).
        mask = verts[:, 2] > 0.0
        verts = verts[mask]

        colors = None
        if color is not None:
            img_bgr = np.asanyarray(color.get_data())
            tex = np.asanyarray(points_obj.get_texture_coordinates(dims=2))
            tex = tex[mask]
            h, w = img_bgr.shape[:2]
            # texcoord (u,v) ∈ [0,1] → пиксельные индексы.
            us = np.clip((tex[:, 0] * w).astype("int32"), 0, w - 1)
            vs = np.clip((tex[:, 1] * h).astype("int32"), 0, h - 1)
            bgr = img_bgr[vs, us]
            colors = bgr[:, ::-1].copy()  # BGR → RGB

        return Frame(
            point_cloud=verts.astype("float32"),
            colors=colors,
            timestamp=datetime.now(UTC).isoformat(),
            intrinsics=self._intrinsics_from_frame(depth),
            metadata={
                "adapter": "realsense", "serial": self.serial,
                "depth_units_m": self._depth_scale, "num_points": int(verts.shape[0]),
            },
            is_mock=False,
        )

    def capture_synchronized(self) -> Frame:
        """RGB + depth + point cloud за один pipeline-цикл."""
        rs = _try_import_pyrealsense()
        if rs is None:
            raise SdkUnavailableError(gettext("pyrealsense2 не доступен."))
        import numpy as np

        frames = self._wait_for_aligned()
        color = frames.get_color_frame()
        depth = frames.get_depth_frame()
        if not color or not depth:
            raise CameraError("Incomplete frame set from RealSense.")
        img_bgr = np.asanyarray(color.get_data())
        rgb = img_bgr[:, :, ::-1].copy()
        depth_m = np.asanyarray(depth.get_data()).astype("float32") * self._depth_scale

        pc = rs.pointcloud()
        pc.map_to(color)
        points_obj = pc.calculate(depth)
        verts = np.asanyarray(points_obj.get_vertices(dims=2))
        mask = verts[:, 2] > 0.0
        verts = verts[mask]
        tex = np.asanyarray(points_obj.get_texture_coordinates(dims=2))[mask]
        h, w = img_bgr.shape[:2]
        us = np.clip((tex[:, 0] * w).astype("int32"), 0, w - 1)
        vs = np.clip((tex[:, 1] * h).astype("int32"), 0, h - 1)
        colors = img_bgr[vs, us][:, ::-1].copy()

        return Frame(
            rgb=rgb,
            depth=depth_m,
            point_cloud=verts.astype("float32"),
            colors=colors,
            timestamp=datetime.now(UTC).isoformat(),
            intrinsics=self._intrinsics_from_frame(color),
            metadata={"adapter": "realsense", "serial": self.serial, "synchronized": True},
            is_mock=False,
        )
