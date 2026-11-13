"""
OpenCVCameraAdapter — универсальный адаптер для USB-камер через OpenCV (cv2).

Поддерживает любую UVC-совместимую камеру:
    - Windows: Media Foundation / DirectShow.
    - Linux: V4L2 (/dev/video*).
    - macOS: AVFoundation.

Что умеет:
    - RGB capture (cv2.VideoCapture.read()).
    - Discovery (перебор индексов 0..9; на Linux — /dev/video*).
    - Recording через универсальный GenericRecordingWorker.

Что НЕ умеет:
    - depth: обычные USB-камеры не имеют depth-сенсора.
      → capture_depth() бросает NotSupportedError.
    - point cloud: то же самое.

Если cv2 (opencv-python-headless) не установлен — list_devices возвращает [],
is_sdk_available() → False, open_camera() бросает SdkUnavailableError.

config:
    device_index:   int  → индекс устройства (0,1,2...); приоритет над serial.
    device_path:    str  → явный путь (`/dev/video2` или `1` на Windows).
    resolution:     tuple (W, H), default (1280, 720).
    fps:            int,  default 30.
    pixel_format:   'BGR'|'RGB'|'YUYV' — формат, ожидаемый от cv2 (всегда конвертируется в RGB).
    backend:        'auto'|'msmf'|'dshow'|'v4l2'|'avfoundation' — preferred backend.
    warmup_frames:  int  → "прогрев" auto-exposure, default 3.
    read_timeout_s: float — таймаут на одну операцию read().
"""
from __future__ import annotations

import contextlib
import logging
import os
import platform
import time
from datetime import UTC, datetime

from django.utils.translation import gettext

from .base import (
    BaseCameraAdapter,
    CameraError,
    CameraNotConnectedError,
    DeviceInfo,
    Frame,
    NotSupportedError,
    SdkUnavailableError,
)

logger = logging.getLogger(__name__)


def _try_import_cv2():
    try:
        import cv2

        return cv2
    except Exception:
        return None


def _preferred_backend(cv2_module) -> int:
    """Выбрать backend для cv2.VideoCapture в зависимости от ОС."""
    sysname = platform.system().lower()
    if sysname == "windows":
        # Media Foundation предпочтительнее DirectShow на Windows 10/11.
        return getattr(cv2_module, "CAP_MSMF", getattr(cv2_module, "CAP_DSHOW", 0))
    if sysname == "linux":
        return getattr(cv2_module, "CAP_V4L2", 0)
    if sysname == "darwin":
        return getattr(cv2_module, "CAP_AVFOUNDATION", 0)
    return getattr(cv2_module, "CAP_ANY", 0)


def _backend_id(cv2_module, name: str) -> int:
    """Маппинг строкового backend name → ID."""
    mapping = {
        "auto": getattr(cv2_module, "CAP_ANY", 0),
        "msmf": getattr(cv2_module, "CAP_MSMF", 0),
        "dshow": getattr(cv2_module, "CAP_DSHOW", 0),
        "v4l2": getattr(cv2_module, "CAP_V4L2", 0),
        "avfoundation": getattr(cv2_module, "CAP_AVFOUNDATION", 0),
        "gstreamer": getattr(cv2_module, "CAP_GSTREAMER", 0),
        "ffmpeg": getattr(cv2_module, "CAP_FFMPEG", 0),
    }
    return mapping.get(name.lower(), getattr(cv2_module, "CAP_ANY", 0))


class OpenCVCameraAdapter(BaseCameraAdapter):
    """
    Универсальный USB/UVC адаптер через OpenCV.
    """

    KIND = "webcam"
    SUPPORTS_DEPTH = False  # только RGB: запись с глубиной идёт как rgb_video

    DEFAULT_CONFIG = {
        "device_index": 0,
        "device_path": "",
        "resolution": (1280, 720),
        "fps": 30,
        "backend": "auto",
        "warmup_frames": 3,
        "read_timeout_s": 5.0,
    }

    def __init__(self, serial: str = "", config: dict | None = None):
        super().__init__(serial=serial, config={**self.DEFAULT_CONFIG, **(config or {})})
        self._cap = None
        self._cv2 = None
        self._actual_width = 0
        self._actual_height = 0
        self._actual_fps = 0.0
        self._backend_used: str = ""

    # ---------------------------------------------------------------
    # SDK / Discovery
    # ---------------------------------------------------------------
    @classmethod
    def is_sdk_available(cls) -> bool:
        return _try_import_cv2() is not None

    @classmethod
    def list_devices(cls) -> list[DeviceInfo]:
        """
        Перебираем индексы 0..9 (для Windows/Mac) или /dev/video* (Linux).
        Очень кратко открываем, считываем 1 кадр, закрываем — если успешно,
        регистрируем устройство.
        """
        cv2 = _try_import_cv2()
        if cv2 is None:
            return []

        sysname = platform.system().lower()
        backend = _preferred_backend(cv2)
        devices: list[DeviceInfo] = []

        candidates: list[tuple[int | str, str]] = []
        if sysname == "linux":
            # Linux: /dev/video* — реальные узлы.
            try:
                dev_dir = "/dev"
                entries = sorted(os.listdir(dev_dir))
                for name in entries:
                    if name.startswith("video") and name[5:].isdigit():
                        path = f"{dev_dir}/{name}"
                        idx = int(name[5:])
                        candidates.append((idx, path))
            except Exception:
                # На системах без /dev (Docker без USB) — просто индексы.
                for i in range(0, 4):
                    candidates.append((i, f"index:{i}"))
        else:
            # Windows / Mac: пробуем индексы 0..9.
            for i in range(0, 10):
                candidates.append((i, f"index:{i}"))

        for source, label in candidates:
            try:
                cap = cv2.VideoCapture(source, backend)
            except Exception:
                continue
            if cap is None:
                continue
            try:
                if not cap.isOpened():
                    cap.release()
                    continue
                # Считываем один кадр чтобы убедиться что камера живая.
                ok, frame = cap.read()
                if not ok or frame is None:
                    cap.release()
                    continue
                h, w = int(frame.shape[0]), int(frame.shape[1])
                serial = f"webcam-{source}" if isinstance(source, int) else f"webcam-{source}"
                devices.append(
                    DeviceInfo(
                        serial=serial,
                        kind=cls.KIND,
                        model_name=f"UVC webcam ({label})",
                        sdk_version=getattr(cv2, "__version__", ""),
                        firmware_version="",
                        supports_rgb=True,
                        supports_depth=False,
                        supports_point_cloud=False,
                        supports_imu=False,
                        extra={
                            "device_index": source,
                            "default_width": w,
                            "default_height": h,
                        },
                    )
                )
            finally:
                with contextlib.suppress(Exception):
                    cap.release()
        return devices

    # ---------------------------------------------------------------
    # Lifecycle
    # ---------------------------------------------------------------
    def _resolve_target(self):
        """Какой index/path передавать в VideoCapture."""
        if self.config.get("device_path"):
            # Может быть путь или строковый индекс.
            return self.config["device_path"]
        if self.config.get("device_index") is not None:
            return int(self.config["device_index"])
        # Fallback: попытаться достать индекс из serial.
        if self.serial and self.serial.startswith("webcam-"):
            with contextlib.suppress(Exception):
                return int(self.serial.split("-", 1)[1])
        return 0

    def open_camera(self) -> None:
        if self._is_open:
            return
        cv2 = _try_import_cv2()
        if cv2 is None:
            raise SdkUnavailableError(
                gettext("OpenCV (cv2) не установлен. Добавьте `opencv-python-headless` "
                "в requirements или установите вручную.")
            )
        self._cv2 = cv2
        backend_name = self.config.get("backend", "auto")
        backend_id = _backend_id(cv2, backend_name) if backend_name != "auto" else _preferred_backend(cv2)
        target = self._resolve_target()

        try:
            cap = cv2.VideoCapture(target, backend_id)
        except Exception as exc:
            raise CameraError(f"OpenCV VideoCapture init failed: {exc}") from exc
        if not cap.isOpened():
            cap.release()
            raise CameraError(gettext('OpenCV не смог открыть устройство {target!r} (backend={backend_name}).').format(target=target, backend_name=backend_name))

        # Запрашиваем разрешение / FPS.
        w, h = self.config["resolution"]
        with contextlib.suppress(Exception):
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, float(w))
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, float(h))
            cap.set(cv2.CAP_PROP_FPS, float(self.config["fps"]))
            # Буфер 1 — берём всегда самый свежий кадр.
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1.0)
        # Прогрев auto-exposure.
        warmup = int(self.config.get("warmup_frames", 3))
        for _ in range(warmup):
            try:
                cap.read()
            except Exception:
                break

        try:
            self._actual_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            self._actual_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            self._actual_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        except Exception:
            self._actual_width = int(w)
            self._actual_height = int(h)
            self._actual_fps = float(self.config["fps"])

        self._cap = cap
        self._is_open = True
        self._last_error = ""
        self._backend_used = backend_name

    def close_camera(self) -> None:
        if not self._is_open:
            return
        try:
            if self._cap is not None:
                self._cap.release()
        finally:
            self._cap = None
            self._is_open = False

    # ---------------------------------------------------------------
    # Captures
    # ---------------------------------------------------------------
    def _read_frame(self):
        """Прочитать один кадр с таймаутом."""
        if not self._is_open or self._cap is None or self._cv2 is None:
            raise CameraNotConnectedError("OpenCV camera not opened.")
        timeout = float(self.config.get("read_timeout_s", 5.0))
        deadline = time.monotonic() + timeout
        last_exc: Exception | None = None
        while time.monotonic() < deadline:
            try:
                ok, frame = self._cap.read()
                if ok and frame is not None:
                    return frame
            except Exception as exc:
                last_exc = exc
            time.sleep(0.01)
        if last_exc:
            raise CameraError(f"OpenCV read failed: {last_exc}") from last_exc
        raise CameraError(f"OpenCV read timeout after {timeout}s.")

    def capture_rgb(self) -> Frame:
        import numpy as np

        if not self._is_open:
            self.open_camera()
        bgr = self._read_frame()
        if bgr is None or bgr.size == 0:
            raise CameraError(gettext("OpenCV вернул пустой кадр."))
        if bgr.ndim == 2:
            rgb = np.stack([bgr, bgr, bgr], axis=-1)
        elif bgr.ndim == 3 and bgr.shape[2] == 3:
            rgb = bgr[:, :, ::-1].copy()
        elif bgr.ndim == 3 and bgr.shape[2] == 4:
            # BGRA → RGB
            rgb = bgr[:, :, [2, 1, 0]].copy()
        else:
            raise CameraError(gettext('Неожиданная форма RGB-кадра: {shape}').format(shape=bgr.shape))

        h, w = int(rgb.shape[0]), int(rgb.shape[1])
        return Frame(
            rgb=rgb,
            timestamp=datetime.now(UTC).isoformat(),
            intrinsics={
                "width": w,
                "height": h,
                "fps": self._actual_fps,
                "calibration": "unknown",
            },
            metadata={
                "adapter": "opencv_webcam",
                "serial": self.serial,
                "backend": self._backend_used,
            },
            is_mock=False,
        )

    # depth/point cloud не поддерживаются обычными USB-камерами — наследуем default.

    def capture_depth(self) -> Frame:  # noqa: D401
        raise NotSupportedError(gettext("USB-камера не имеет depth-сенсора."))

    def capture_point_map(self) -> Frame:  # noqa: D401
        raise NotSupportedError(gettext("USB-камера не имеет depth-сенсора."))

    def capture_point_cloud_raw(self) -> Frame:  # noqa: D401
        raise NotSupportedError(gettext("USB-камера не имеет depth-сенсора."))

    # recording реализован в BaseCameraAdapter через GenericRecordingWorker.
    # USB-камера умеет только RGB, поэтому kind='depth_video' и 'rgb_plus_depth'
    # будут проигнорированы (в worker fallback на rgb_video).
