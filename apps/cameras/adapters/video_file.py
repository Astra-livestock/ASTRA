"""
VideoFileCameraAdapter — «виртуальная камера», читающая локальный видеофайл по кругу.

Зачем нужен:
    1. Демонстрация системы без реальной камеры.
    2. Стабильное reproducible-видео для тестов CV-пайплайнов.
    3. Fallback при недоступности RTSP/USB на демо.

Поведение:
    - open_camera() открывает cv2.VideoCapture(file). Если файла нет — внятная ошибка.
    - capture_rgb() возвращает следующий кадр; при EOF — перематывает в начало (loop).
    - close_camera() освобождает cv2.VideoCapture.
    - Поддерживает «throttle» по target_fps, чтобы синтетический поток не лился со скоростью диска.
    - is_sdk_available() = True только если установлен cv2.

config:
    file_path        : str   — абсолютный или относительный (от MEDIA_ROOT) путь.
    loop             : bool  — повторять видео (default True).
    target_fps       : float — искусственно ограничить FPS (default = native).
    resolution       : tuple — (W,H) — ресайз кадра; None → как есть.
    read_timeout_s   : float — таймаут на read() (default 3.0).
"""
from __future__ import annotations

import contextlib
import logging
import os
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


def _resolve_video_path(raw_path: str) -> str:
    """
    Если путь относительный — пробуем разрешить через MEDIA_ROOT (Django) или
    относительно BASE_DIR. Иначе используем как есть.
    """
    if not raw_path:
        raise CameraError(gettext("config['file_path'] обязателен для VideoFileCameraAdapter."))
    if os.path.isabs(raw_path) and os.path.exists(raw_path):
        return raw_path
    # Попытка через Django settings.
    with contextlib.suppress(Exception):
        from django.conf import settings

        media_root = getattr(settings, "MEDIA_ROOT", None)
        if media_root:
            candidate = os.path.join(str(media_root), raw_path)
            if os.path.exists(candidate):
                return candidate
        base_dir = getattr(settings, "BASE_DIR", None)
        if base_dir:
            candidate = os.path.join(str(base_dir), raw_path)
            if os.path.exists(candidate):
                return candidate
    if os.path.exists(raw_path):
        return raw_path
    raise CameraError(gettext('Видеофайл не найден: {raw_path}').format(raw_path=raw_path))


class VideoFileCameraAdapter(BaseCameraAdapter):
    """
    Эмуляция камеры на основе локального видеофайла. Безопасен для демо.
    """

    KIND = "video_file"
    SUPPORTS_DEPTH = False  # только RGB: запись с глубиной идёт как rgb_video

    DEFAULT_CONFIG = {
        "file_path": "",
        "loop": True,
        "target_fps": 0.0,   # 0 = брать FPS видео; иначе throttle
        "resolution": None,  # (W,H) или None
        "read_timeout_s": 3.0,
    }

    def __init__(self, serial: str = "", config: dict | None = None):
        super().__init__(serial=serial, config={**self.DEFAULT_CONFIG, **(config or {})})
        self._cap = None
        self._cv2 = None
        self._native_fps: float = 0.0
        self._target_fps: float = 0.0
        self._frame_interval_s: float = 0.0
        self._last_frame_ts: float = 0.0
        self._frame_counter: int = 0
        self._actual_width: int = 0
        self._actual_height: int = 0
        self._resolved_path: str = ""

    # ---------------------------------------------------------------
    # SDK / Discovery
    # ---------------------------------------------------------------
    @classmethod
    def is_sdk_available(cls) -> bool:
        return _try_import_cv2() is not None

    @classmethod
    def list_devices(cls) -> list[DeviceInfo]:
        """
        Discovery видео-файлов невозможна — пользователь регистрирует
        камеру вручную с путём к mp4.
        """
        return []

    # ---------------------------------------------------------------
    # Lifecycle
    # ---------------------------------------------------------------
    def open_camera(self) -> None:
        if self._is_open:
            return
        cv2 = _try_import_cv2()
        if cv2 is None:
            raise SdkUnavailableError(
                gettext("OpenCV (cv2) не установлен. Установите `opencv-python-headless`."),
            )
        self._cv2 = cv2
        raw_path = str(self.config.get("file_path") or "").strip()
        self._resolved_path = _resolve_video_path(raw_path)
        try:
            cap = cv2.VideoCapture(self._resolved_path)
        except Exception as exc:
            raise CameraError(f"VideoCapture init failed: {exc}") from exc
        if not cap.isOpened():
            cap.release()
            raise CameraError(
                gettext('OpenCV не открыл файл {resolved_path!r} — формат не поддерживается?').format(resolved_path=self._resolved_path),
            )

        try:
            self._actual_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            self._actual_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            self._native_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        except Exception:
            self._actual_width = 0
            self._actual_height = 0
            self._native_fps = 0.0

        # Throttle: если задан target_fps — спим между кадрами; иначе используем native.
        target = float(self.config.get("target_fps") or 0.0)
        self._target_fps = target if target > 0 else self._native_fps
        self._frame_interval_s = (1.0 / self._target_fps) if self._target_fps > 0 else 0.0

        self._cap = cap
        self._is_open = True
        self._last_error = ""
        self._last_frame_ts = 0.0
        logger.info(
            "VideoFileCamera opened: %s (native_fps=%.2f, target_fps=%.2f, %dx%d)",
            self._resolved_path, self._native_fps, self._target_fps,
            self._actual_width, self._actual_height,
        )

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
    def _maybe_throttle(self) -> None:
        if self._frame_interval_s <= 0:
            return
        now = time.monotonic()
        if self._last_frame_ts == 0.0:
            self._last_frame_ts = now
            return
        elapsed = now - self._last_frame_ts
        wait = self._frame_interval_s - elapsed
        if wait > 0:
            time.sleep(min(wait, 0.5))  # никогда не спим > 0.5 сек (DoS-защита)
        self._last_frame_ts = time.monotonic()

    def _read_one(self):
        """Прочитать кадр + loop при EOF."""
        if self._cap is None or self._cv2 is None:
            raise CameraNotConnectedError("VideoFile camera not opened.")
        cv2 = self._cv2
        ok, frame = self._cap.read()
        if (not ok or frame is None) and self.config.get("loop", True):
            # Перемотать в начало.
            try:
                self._cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            except Exception:
                # Некоторые контейнеры не позволяют seek — переоткрываем.
                self._cap.release()
                self._cap = cv2.VideoCapture(self._resolved_path)
            ok, frame = self._cap.read()
        if not ok or frame is None:
            raise CameraError(gettext("Не удалось прочитать кадр (даже после loop-перемотки)."))
        return frame

    def capture_rgb(self) -> Frame:
        import numpy as np

        if not self._is_open:
            self.open_camera()

        timeout = float(self.config.get("read_timeout_s", 3.0))
        deadline = time.monotonic() + timeout
        last_exc: Exception | None = None
        while time.monotonic() < deadline:
            try:
                bgr = self._read_one()
                if bgr is not None and bgr.size > 0:
                    break
            except Exception as exc:
                last_exc = exc
                time.sleep(0.05)
        else:
            if last_exc:
                raise CameraError(f"VideoFile read failed: {last_exc}") from last_exc
            raise CameraError(f"VideoFile read timeout {timeout}s.")

        # Опциональный resize.
        res = self.config.get("resolution")
        cv2 = self._cv2
        if res and isinstance(res, tuple | list) and len(res) == 2 and cv2 is not None:
            with contextlib.suppress(Exception):
                bgr = cv2.resize(bgr, (int(res[0]), int(res[1])))
        if bgr.ndim == 3 and bgr.shape[2] == 3:
            rgb = bgr[:, :, ::-1].copy()
        elif bgr.ndim == 3 and bgr.shape[2] == 4:
            rgb = bgr[:, :, [2, 1, 0]].copy()
        elif bgr.ndim == 2:
            rgb = np.stack([bgr, bgr, bgr], axis=-1)
        else:
            raise CameraError(gettext('Неожиданная форма кадра: {shape}').format(shape=bgr.shape))

        self._frame_counter += 1
        self._maybe_throttle()
        h, w = int(rgb.shape[0]), int(rgb.shape[1])
        return Frame(
            rgb=rgb,
            timestamp=datetime.now(UTC).isoformat(),
            intrinsics={
                "width": w,
                "height": h,
                "fps": self._target_fps,
                "calibration": "unknown",
            },
            metadata={
                "adapter": "video_file",
                "source_path": os.path.basename(self._resolved_path),
                "frame_index": self._frame_counter,
                "is_loop_source": bool(self.config.get("loop", True)),
            },
            # is_mock=False, потому что это РЕАЛЬНОЕ видео-содержимое; пометка mock
            # только для синтетических MockCameraAdapter-кадров.
            is_mock=False,
        )

    def capture_depth(self) -> Frame:  # noqa: D401
        raise NotSupportedError(gettext("VideoFileCameraAdapter — только RGB."))

    def capture_point_map(self) -> Frame:  # noqa: D401
        raise NotSupportedError(gettext("VideoFileCameraAdapter — только RGB."))

    def capture_point_cloud_raw(self) -> Frame:  # noqa: D401
        raise NotSupportedError(gettext("VideoFileCameraAdapter — только RGB."))
