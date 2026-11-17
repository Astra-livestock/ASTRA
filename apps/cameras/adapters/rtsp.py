"""
RTSPCameraAdapter — адаптер для IP-камер по RTSP (через OpenCV/FFMPEG).

Поддерживает любую RTSP/HTTP-камеру: ONVIF-совместимые камеры наблюдения,
Hikvision, Dahua, и т.д. Использует cv2.VideoCapture с CAP_FFMPEG.

Возможности:
    - RGB capture (последний кадр).
    - Recording через универсальный GenericRecordingWorker.
    - Auto-reconnect при потере связи.
    - Timeout на чтение кадра.

Что НЕ умеет:
    - depth (RTSP — это всегда RGB-видеопоток).
    - point cloud.

Если cv2 / FFMPEG недоступен — list_devices возвращает [], is_sdk_available() → False.

config:
    url:               str (обязательно) — RTSP-URL, например "rtsp://user:pass@1.2.3.4:554/Streaming/Channels/101".
    transport:         'tcp'|'udp' (default 'tcp' — стабильнее).
    open_timeout_s:    float (default 10.0).
    read_timeout_s:    float (default 5.0).
    reconnect_attempts:int (default 5).
    reconnect_backoff_s:float (default 2.0).
    latency_ms:        int — желаемая буферизация (только подсказка).
    enable_audio:      bool — обычно False (мы пишем только видео).
    extra_options:     dict — пары `name=value` для OpenCV (env FFMPEG options).
"""
from __future__ import annotations

import contextlib
import logging
import os
import time
from datetime import UTC, datetime
from urllib.parse import urlparse, urlunparse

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


def _safe_url_for_log(url: str) -> str:
    """Замаскировать password в URL для логирования."""
    with contextlib.suppress(Exception):
        parsed = urlparse(url)
        if parsed.password:
            netloc = parsed.netloc.replace(f":{parsed.password}@", ":***@")
            return urlunparse(parsed._replace(netloc=netloc))
    return url


_ALLOWED_URL_SCHEMES = ("rtsp", "rtsps", "rtspt", "http", "https")


def _validate_source_url(url: str) -> None:
    """Allowlist схем источника (CWE-918 / SSRF-hardening).

    cv2+FFMPEG умеет открывать не только rtsp://, но и file://, pipe:, concat:,
    subfile:, data: и пр. Без проверки оператор камеры (роль camera:write) мог бы
    нацелить backend на локальные файлы или внутренние адреса. Разрешаем только
    сетевые камера-схемы (RTSP-семейство + HTTP(S) для MJPEG-камер).
    """
    from urllib.parse import urlparse

    scheme = (urlparse(url).scheme or "").lower()
    if scheme not in _ALLOWED_URL_SCHEMES:
        raise CameraError(
            gettext("Недопустимая схема URL источника: '{scheme_or}'. Разрешены только {join}.").format(scheme_or=scheme or '∅', join=', '.join(_ALLOWED_URL_SCHEMES))
        )


def _apply_ffmpeg_options(cv2_module, options: dict, transport: str) -> None:
    """
    Передать FFMPEG-опции в cv2 через переменную окружения OPENCV_FFMPEG_CAPTURE_OPTIONS.
    cv2 читает её при создании VideoCapture с CAP_FFMPEG.
    """
    pieces: list[str] = []
    # rtsp_transport
    pieces.append(f"rtsp_transport;{transport}")
    # stimeout (микросекунды, FFMPEG-параметр) — таймаут на TCP-сокет.
    pieces.append(f"stimeout;{10_000_000}")
    # max_delay, чтобы декодер не накапливал отстающие пакеты.
    pieces.append("max_delay;500000")
    for k, v in (options or {}).items():
        pieces.append(f"{k};{v}")
    os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "|".join(pieces)


class RTSPCameraAdapter(BaseCameraAdapter):
    """
    Адаптер для IP-камер по RTSP/HTTP. Использует cv2 + FFMPEG.

    Особенности:
        - Discovery РОВНО как сетевая операция не поддерживается (нет общего
          ONVIF-discovery без внешних библиотек). Пользователь сам регистрирует
          камеру с известным URL.
        - list_devices() возвращает [] всегда (kind присутствует, но physical
          discovery невозможна без ONVIF-зонда).
    """

    KIND = "rtsp"
    SUPPORTS_DEPTH = False  # только RGB: запись с глубиной идёт как rgb_video

    DEFAULT_CONFIG = {
        "url": "",
        "transport": "tcp",
        "open_timeout_s": 10.0,
        "read_timeout_s": 5.0,
        "reconnect_attempts": 5,
        "reconnect_backoff_s": 2.0,
        "latency_ms": 200,
        "extra_options": {},
    }

    def __init__(self, serial: str = "", config: dict | None = None):
        super().__init__(serial=serial, config={**self.DEFAULT_CONFIG, **(config or {})})
        self._cap = None
        self._cv2 = None
        self._actual_width = 0
        self._actual_height = 0
        self._actual_fps = 0.0
        self._connect_attempts = 0

    # ---------------------------------------------------------------
    # SDK / Discovery
    # ---------------------------------------------------------------
    @classmethod
    def is_sdk_available(cls) -> bool:
        return _try_import_cv2() is not None

    @classmethod
    def list_devices(cls) -> list[DeviceInfo]:
        """
        Discovery RTSP-камер не поддерживается (нужен ONVIF-сканер).
        Возвращаем пустой список — UI должен предложить ручную регистрацию.
        """
        return []

    # ---------------------------------------------------------------
    # Lifecycle
    # ---------------------------------------------------------------
    def _build_cap(self):
        cv2 = self._cv2
        url = self.config.get("url")
        if not url:
            raise CameraError(gettext("config['url'] обязателен для RTSP-камеры."))
        _validate_source_url(url)
        # Применяем ffmpeg-опции через env.
        _apply_ffmpeg_options(cv2, self.config.get("extra_options", {}), self.config.get("transport", "tcp"))
        backend_id = getattr(cv2, "CAP_FFMPEG", 0)
        try:
            cap = cv2.VideoCapture(url, backend_id)
        except Exception as exc:
            raise CameraError(f"VideoCapture init failed: {exc}") from exc
        return cap

    def open_camera(self) -> None:
        if self._is_open:
            return
        cv2 = _try_import_cv2()
        if cv2 is None:
            raise SdkUnavailableError(
                gettext("OpenCV (cv2) с FFMPEG-поддержкой не установлен. "
                "Добавьте `opencv-python-headless` в requirements.")
            )
        self._cv2 = cv2
        url_safe = _safe_url_for_log(self.config.get("url", ""))

        attempts = max(1, int(self.config.get("reconnect_attempts", 5)))
        backoff = max(0.1, float(self.config.get("reconnect_backoff_s", 2.0)))
        timeout = float(self.config.get("open_timeout_s", 10.0))

        last_exc: Exception | None = None
        for attempt in range(1, attempts + 1):
            self._connect_attempts = attempt
            try:
                cap = self._build_cap()
                if not cap.isOpened():
                    cap.release()
                    raise CameraError("VideoCapture.isOpened() == False")
                # Считываем 1 кадр для проверки.
                deadline = time.monotonic() + timeout
                ok = False
                frame = None
                while time.monotonic() < deadline:
                    try:
                        ok, frame = cap.read()
                        if ok and frame is not None:
                            break
                    except Exception as exc_inner:
                        last_exc = exc_inner
                    time.sleep(0.1)
                if not ok or frame is None:
                    cap.release()
                    raise CameraError(gettext("RTSP open: первый кадр не получен в течение timeout."))

                # Успех.
                try:
                    self._actual_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                    self._actual_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                    self._actual_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
                except Exception:
                    self._actual_width = int(frame.shape[1])
                    self._actual_height = int(frame.shape[0])
                    self._actual_fps = 0.0

                self._cap = cap
                self._is_open = True
                self._last_error = ""
                logger.info("RTSP camera opened: %s (attempt=%d)", url_safe, attempt)
                return
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "RTSP open attempt %d/%d failed for %s: %s",
                    attempt, attempts, url_safe, exc,
                )
                time.sleep(backoff * attempt)

        # Все попытки исчерпаны.
        err = str(last_exc) if last_exc else "unknown"
        self._last_error = err
        raise CameraError(gettext('RTSP-камера {url_safe} недоступна после {attempts} попыток: {err}').format(url_safe=url_safe, attempts=attempts, err=err))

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
        """Прочитать кадр; при ошибке — попытка переподключения."""
        if not self._is_open or self._cap is None or self._cv2 is None:
            raise CameraNotConnectedError("RTSP camera not opened.")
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
            time.sleep(0.02)

        # Попытка переподключиться один раз.
        try:
            self.close_camera()
            self.open_camera()
            ok, frame = self._cap.read() if self._cap is not None else (False, None)
            if ok and frame is not None:
                return frame
        except Exception as exc:
            last_exc = exc

        if last_exc:
            raise CameraError(f"RTSP read failed: {last_exc}") from last_exc
        raise CameraError(f"RTSP read timeout after {timeout}s.")

    def capture_rgb(self) -> Frame:
        import numpy as np

        if not self._is_open:
            self.open_camera()
        bgr = self._read_frame()
        if bgr is None or bgr.size == 0:
            raise CameraError(gettext("RTSP вернул пустой кадр."))
        if bgr.ndim == 3 and bgr.shape[2] == 3:
            rgb = bgr[:, :, ::-1].copy()
        elif bgr.ndim == 3 and bgr.shape[2] == 4:
            rgb = bgr[:, :, [2, 1, 0]].copy()
        elif bgr.ndim == 2:
            rgb = np.stack([bgr, bgr, bgr], axis=-1)
        else:
            raise CameraError(gettext('Неожиданная форма RTSP-кадра: {shape}').format(shape=bgr.shape))

        h, w = int(rgb.shape[0]), int(rgb.shape[1])
        return Frame(
            rgb=rgb,
            timestamp=datetime.now(UTC).isoformat(),
            intrinsics={
                "width": w,
                "height": h,
                "fps": self._actual_fps,
            },
            metadata={
                "adapter": "rtsp",
                "url_masked": _safe_url_for_log(self.config.get("url", "")),
                "transport": self.config.get("transport", "tcp"),
            },
            is_mock=False,
        )

    def capture_depth(self) -> Frame:
        raise NotSupportedError(gettext("RTSP — поток только RGB, depth недоступен."))

    def capture_point_map(self) -> Frame:
        raise NotSupportedError(gettext("RTSP — поток только RGB, point_map недоступен."))

    def capture_point_cloud_raw(self) -> Frame:
        raise NotSupportedError(gettext("RTSP — поток только RGB, point_cloud недоступен."))

    # recording реализован в BaseCameraAdapter через GenericRecordingWorker.
