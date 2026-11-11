"""
MockCameraAdapter — синтетическая камера для CI, dev и demo.

Генерирует:
    - RGB: цветной градиент с штампом времени и серийником.
    - Depth: концентрические круги (центр ближе) + лёгкий шум.
    - Point cloud: воксельная сетка перед камерой + детерминированный шум.

Все возвращаемые Frame имеют is_mock=True — это гарантирует, что mock-данные
никогда не используются в production-выводах.
"""
from __future__ import annotations

import contextlib
import math
from datetime import UTC, datetime

from .base import BaseCameraAdapter, DeviceInfo, Frame


class MockCameraAdapter(BaseCameraAdapter):
    """
    Виртуальная камера для CI/dev. Не требует SDK.

    config:
        resolution: tuple (W, H) — дефолт (640, 480).
        fps: int — целевая частота кадров для preview.
        depth_min_m: float — минимальная дистанция.
        depth_max_m: float — максимальная дистанция.
        animal_signal: bool — рисовать ли тёмный bounding-box "животное"
            (для тестов counting/health).
    """

    KIND = "mock"

    DEFAULT_INTRINSICS = {
        "fx": 525.0, "fy": 525.0, "cx": 319.5, "cy": 239.5,
        "width": 640, "height": 480, "depth_units_m": 1.0,
    }

    def __init__(self, serial: str = "mock-0001", config: dict | None = None):
        super().__init__(serial=serial, config=config or {})
        self.resolution = tuple(self.config.get("resolution", (640, 480)))
        self.fps = int(self.config.get("fps", 15))
        self.depth_min_m = float(self.config.get("depth_min_m", 0.3))
        self.depth_max_m = float(self.config.get("depth_max_m", 4.5))
        self.animal_signal = bool(self.config.get("animal_signal", True))
        self._frame_counter = 0

    # --- discovery / lifecycle ---
    @classmethod
    def list_devices(cls) -> list[DeviceInfo]:
        # В тестах/CI всегда есть один mock-серийник.
        return [
            DeviceInfo(
                serial="mock-0001",
                kind=cls.KIND,
                model_name="MockCam",
                sdk_version="mock-1.0",
                supports_rgb=True,
                supports_depth=True,
                supports_point_cloud=True,
                supports_imu=False,
                extra={"warning": "mock data — not for production decisions"},
            )
        ]

    @classmethod
    def is_sdk_available(cls) -> bool:
        return True

    def open_camera(self) -> None:
        self._is_open = True
        self._last_error = ""

    def close_camera(self) -> None:
        self._is_open = False

    # --- frame generation ---
    def _now_iso(self) -> str:
        return datetime.now(UTC).isoformat()

    def _gen_rgb(self):
        """Цветной градиент + диагональная полоса + (опционально) силуэт."""
        import numpy as np

        w, h = self.resolution
        # Базовый градиент: каналы зависят от координат.
        x = np.linspace(0, 255, w, dtype=np.float32)
        y = np.linspace(0, 255, h, dtype=np.float32)
        xv, yv = np.meshgrid(x, y)
        r = xv
        g = yv
        b = 128.0 + 64.0 * np.sin((xv + yv) / 30.0)
        img = np.stack([r, g, b], axis=-1).clip(0, 255).astype(np.uint8)

        # Штамп frame counter.
        with contextlib.suppress(Exception):  # pragma: no cover - Pillow ImageDraw text может пасть без font
            from PIL import Image, ImageDraw  # noqa
            pil = Image.fromarray(img)
            draw = ImageDraw.Draw(pil)
            label = f"MOCK frame={self._frame_counter} ts={self._now_iso()[:19]} sn={self.serial}"
            draw.rectangle((0, 0, w, 20), fill=(0, 0, 0))
            draw.text((4, 4), label, fill=(255, 255, 255))
            if self.animal_signal:
                # Тёмный силуэт "животного" — bounding box посередине.
                xc = w // 2 + int(20 * math.sin(self._frame_counter / 8.0))
                yc = h // 2
                bw, bh = w // 4, h // 3
                draw.rectangle(
                    (xc - bw // 2, yc - bh // 2, xc + bw // 2, yc + bh // 2),
                    fill=(60, 50, 30),
                    outline=(255, 200, 0),
                    width=2,
                )
            img = np.array(pil)
        return img

    def _gen_depth(self):
        """Концентрические круги + шум."""
        import numpy as np

        w, h = self.resolution
        xv, yv = np.meshgrid(np.arange(w), np.arange(h))
        cx, cy = w // 2, h // 2
        r = np.sqrt((xv - cx) ** 2 + (yv - cy) ** 2)
        # Дистанция растёт линейно от центра.
        max_r = math.hypot(cx, cy)
        depth = self.depth_min_m + (self.depth_max_m - self.depth_min_m) * (r / max_r)
        # Лёгкий детерминированный шум на основе frame counter.
        rng = np.random.default_rng(seed=(self._frame_counter or 1) * 31)
        depth = depth + rng.normal(0.0, 0.005, size=depth.shape)
        return depth.astype(np.float32)

    def _gen_point_cloud(self, depth):
        """Backproject depth → point cloud, используя дефолтные intrinsics."""
        import numpy as np

        K = self.DEFAULT_INTRINSICS  # noqa: N806 — K: общепринятое обозначение матрицы камеры
        fx, fy = K["fx"], K["fy"]
        cx, cy = K["cx"], K["cy"]
        h, w = depth.shape
        # Прорежаем для скорости (8x downsample).
        step = 8
        ys, xs = np.mgrid[0:h:step, 0:w:step]
        z = depth[ys, xs]
        valid = (z > 0.0) & (z < self.depth_max_m + 1.0)
        z = z[valid]
        xs = xs[valid]
        ys = ys[valid]
        x = (xs - cx) * z / fx
        y = (ys - cy) * z / fy
        points = np.stack([x.astype(np.float32), y.astype(np.float32), z.astype(np.float32)], axis=-1)
        return points

    # --- captures ---
    def capture_rgb(self) -> Frame:
        if not self._is_open:
            self.open_camera()
        self._frame_counter += 1
        rgb = self._gen_rgb()
        return Frame(
            rgb=rgb,
            timestamp=self._now_iso(),
            intrinsics=dict(self.DEFAULT_INTRINSICS),
            metadata={"adapter": "mock", "frame": self._frame_counter},
            is_mock=True,
        )

    def capture_depth(self) -> Frame:
        if not self._is_open:
            self.open_camera()
        self._frame_counter += 1
        depth = self._gen_depth()
        return Frame(
            depth=depth,
            timestamp=self._now_iso(),
            intrinsics=dict(self.DEFAULT_INTRINSICS),
            metadata={"adapter": "mock", "frame": self._frame_counter, "depth_units_m": 1.0},
            is_mock=True,
        )

    def capture_point_map(self) -> Frame:
        """Визуализация depth (jet colormap → RGB)."""
        import numpy as np

        if not self._is_open:
            self.open_camera()
        depth = self._gen_depth()
        d_norm = (depth - depth.min()) / max(1e-6, (depth.max() - depth.min()))
        # Простой синтетический colormap: hot → синий ближний, красный дальний.
        r = (d_norm * 255).astype(np.uint8)
        g = ((1.0 - np.abs(d_norm - 0.5) * 2.0) * 255).clip(0, 255).astype(np.uint8)
        b = ((1.0 - d_norm) * 255).astype(np.uint8)
        rgb = np.stack([r, g, b], axis=-1)
        self._frame_counter += 1
        return Frame(
            rgb=rgb,
            timestamp=self._now_iso(),
            intrinsics=dict(self.DEFAULT_INTRINSICS),
            metadata={"adapter": "mock", "frame": self._frame_counter, "kind": "point_map"},
            is_mock=True,
        )

    def capture_point_cloud_raw(self) -> Frame:
        if not self._is_open:
            self.open_camera()
        depth = self._gen_depth()
        points = self._gen_point_cloud(depth)
        self._frame_counter += 1
        return Frame(
            depth=depth,
            point_cloud=points,
            timestamp=self._now_iso(),
            intrinsics=dict(self.DEFAULT_INTRINSICS),
            metadata={"adapter": "mock", "frame": self._frame_counter, "voxel": False},
            is_mock=True,
        )

    def capture_synchronized(self) -> Frame:
        """Одновременно RGB + depth + point cloud (детерминированно для frame_counter)."""
        if not self._is_open:
            self.open_camera()
        rgb = self._gen_rgb()
        depth = self._gen_depth()
        points = self._gen_point_cloud(depth)
        self._frame_counter += 1
        return Frame(
            rgb=rgb,
            depth=depth,
            point_cloud=points,
            timestamp=self._now_iso(),
            intrinsics=dict(self.DEFAULT_INTRINSICS),
            metadata={"adapter": "mock", "frame": self._frame_counter, "synchronized": True},
            is_mock=True,
        )
