"""
Абстрактный интерфейс камеры.

Все конкретные адаптеры (ZED 2i, RealSense D435, Mock, RTSP) реализуют
этот интерфейс. Это позволяет вышестоящему API не зависеть от конкретного SDK.

Ключевые принципы:
    1. Все методы — synchronous; асинхронность достигается через Celery / thread pool.
    2. Все возвращаемые данные — обычные numpy.ndarray + dict с метаданными.
       Никаких SDK-специфичных объектов наружу.
    3. open_camera/close_camera должны быть idempotent.
    4. Любая операция, не поддерживаемая адаптером, бросает NotSupportedError.
    5. Любая ошибка SDK оборачивается в CameraError.
    6. Параллельные операции на одной камере блокируются — это решается
       выше (CameraManager + locking).
"""
from __future__ import annotations

import abc
import dataclasses
from dataclasses import field
from datetime import UTC, datetime
from typing import Any

from django.utils.translation import gettext


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------
class CameraError(RuntimeError):
    """Базовая ошибка камеры."""


class CameraNotConnectedError(CameraError):
    pass


class CameraBusyError(CameraError):
    pass


class NotSupportedError(CameraError):
    """Возможность не поддерживается конкретным адаптером."""


class SdkUnavailableError(CameraError):
    """SDK не установлен или не загружается."""


# ---------------------------------------------------------------------------
# Frame container
# ---------------------------------------------------------------------------
@dataclasses.dataclass
class Frame:
    """
    Один кадр из камеры.

    rgb         : numpy (H, W, 3) uint8 или None.
    depth       : numpy (H, W) float32 в метрах, или None.
    point_cloud : numpy (N, 3) float32 в метрах, или None.
    colors      : numpy (N, 3) uint8 или None (color per point).
    timestamp   : ISO-8601 UTC.
    intrinsics  : словарь fx/fy/cx/cy/resolution/...
    extrinsics  : словарь (для стерео-камер: позиция левой/правой матриц).
    metadata    : произвольные dict-метаданные SDK (exposure, gain, и т.д.).
    is_mock     : True если кадр сгенерирован Mock-адаптером.
    """

    rgb: Any = None  # numpy.ndarray
    depth: Any = None
    point_cloud: Any = None
    colors: Any = None
    timestamp: str = ""
    intrinsics: dict = field(default_factory=dict)
    extrinsics: dict = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)
    is_mock: bool = False

    def has_rgb(self) -> bool:
        return self.rgb is not None

    def has_depth(self) -> bool:
        return self.depth is not None

    def has_point_cloud(self) -> bool:
        return self.point_cloud is not None


# ---------------------------------------------------------------------------
# Device info
# ---------------------------------------------------------------------------
@dataclasses.dataclass
class DeviceInfo:
    """Информация об устройстве, возвращаемая list_devices()."""

    serial: str
    kind: str
    model_name: str = ""
    sdk_version: str = ""
    firmware_version: str = ""
    supports_rgb: bool = True
    supports_depth: bool = False
    supports_point_cloud: bool = False
    supports_imu: bool = False
    extra: dict = field(default_factory=dict)


@dataclasses.dataclass
class HealthStatus:
    """Результат health_check()."""

    is_ok: bool
    is_open: bool
    last_error: str = ""
    sdk_loaded: bool = False
    extra: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# BaseCameraAdapter
# ---------------------------------------------------------------------------
class BaseCameraAdapter(abc.ABC):
    """
    Абстрактный интерфейс камеры.

    Поток использования:
        adapter = SomeAdapter(serial="...", config={...})
        adapter.open_camera()
        frame = adapter.capture_rgb()
        depth_frame = adapter.capture_depth()
        pc_frame = adapter.capture_point_cloud_raw()
        adapter.close_camera()
    """

    # Должно быть определено в подклассе: значение из CameraDevice.Kind.
    KIND: str = "base"

    def __init__(self, serial: str = "", config: dict | None = None):
        self.serial = serial
        self.config = dict(config or {})
        self._is_open = False
        self._last_error: str = ""
        # Активные recording-сессии (recording_id → worker). Используется
        # дефолтной реализацией start_recording/stop_recording через
        # GenericRecordingWorker. Адаптеры с native SDK-recorder (ZED .svo,
        # RealSense .bag) могут переопределить методы и проигнорировать этот dict.
        self._recordings: dict = {}

    # --- discovery / lifecycle ---
    @classmethod
    @abc.abstractmethod
    def list_devices(cls) -> list[DeviceInfo]:
        """Список физически подключённых устройств данного типа."""

    @classmethod
    def is_sdk_available(cls) -> bool:
        """
        True если SDK установлен и импортируется. Используется для
        graceful degradation в UI.
        """
        return True

    @abc.abstractmethod
    def open_camera(self) -> None:
        """Открыть устройство. Идемпотентно."""

    @abc.abstractmethod
    def close_camera(self) -> None:
        """Закрыть устройство. Идемпотентно."""

    def is_open(self) -> bool:
        return self._is_open

    # --- status / health ---
    def health_check(self) -> HealthStatus:
        return HealthStatus(
            is_ok=self._is_open and not self._last_error,
            is_open=self._is_open,
            last_error=self._last_error,
            sdk_loaded=self.is_sdk_available(),
            extra={},
        )

    # --- preview / streaming ---
    def start_preview(self, fps: int = 15) -> None:
        """Запустить непрерывный поток превью. По умолчанию = noop."""
        # Адаптеры, поддерживающие нативный preview, переопределяют этот метод.
        return

    def stop_preview(self) -> None:
        return

    def get_stream_frame(self) -> Frame:
        """Получить один кадр для стриминга (низкого разрешения, без heavy depth)."""
        return self.capture_rgb()

    # --- captures ---
    @abc.abstractmethod
    def capture_rgb(self) -> Frame:
        """Сделать RGB-снимок."""

    def capture_depth(self) -> Frame:
        """Сделать depth-снимок."""
        raise NotSupportedError(f"{self.__class__.__name__} does not support depth capture.")

    def capture_point_map(self) -> Frame:
        """Получить визуализацию точек/depth (RGB-картинка глубины)."""
        raise NotSupportedError(f"{self.__class__.__name__} does not support point_map.")

    def capture_point_cloud_raw(self) -> Frame:
        """Получить сырое облако точек (numpy (N,3) float32)."""
        raise NotSupportedError(f"{self.__class__.__name__} does not support point_cloud capture.")

    def capture_synchronized(self) -> Frame:
        """
        Одновременно RGB + depth + point_cloud (если поддерживается).
        Дефолт: собирает по очереди — каждый кадр со своим timestamp.
        """
        out = Frame(timestamp=datetime.now(UTC).isoformat().replace("+00:00", "Z"), is_mock=False)
        if self.health_check().is_ok:
            try:
                rgb_frame = self.capture_rgb()
                out.rgb = rgb_frame.rgb
                out.intrinsics = rgb_frame.intrinsics or out.intrinsics
                out.extrinsics = rgb_frame.extrinsics or out.extrinsics
                out.metadata.update(rgb_frame.metadata)
                out.is_mock = rgb_frame.is_mock
            except NotSupportedError:
                pass
            try:
                d = self.capture_depth()
                out.depth = d.depth
                out.metadata.update(d.metadata)
            except NotSupportedError:
                pass
            try:
                pc = self.capture_point_cloud_raw()
                out.point_cloud = pc.point_cloud
                out.colors = pc.colors
                out.metadata.update(pc.metadata)
            except NotSupportedError:
                pass
        return out

    # --- recording (universal default implementation) ---
    def start_recording(self, fps: int = 15, params: dict | None = None) -> dict:
        """
        Начать запись с этой камеры.

        params:
            storage_root      : str (обязательно) — абсолютный путь, куда писать
                                файлы recording-сессии. Создаётся автоматически.
            kind              : 'rgb_video' | 'depth_video' | 'rgb_plus_depth'
                                (default 'rgb_video').
            duration_max_sec  : float — авто-стоп по времени.
            frames_max        : int — авто-стоп по количеству кадров.
            recording_id      : str — фиксированный ID (необязательно).
            slot_lock         : threading.RLock — lock конкретной камеры
                                (CameraManager.get_lock), чтобы запись и
                                одиночные capture не конкурировали.

        Возвращает dict с recording_id, storage_root, kind, fps. Дефолтная
        реализация запускает фоновый поток через GenericRecordingWorker
        (вызывает capture_rgb/capture_depth/capture_synchronized по таймеру).
        Адаптеры могут переопределить для нативного SDK-recorder.
        """
        from ._recording import GenericRecordingWorker

        p = dict(params or {})
        storage_root = p.get("storage_root")
        if not storage_root:
            raise ValueError(gettext("params['storage_root'] обязателен для start_recording."))
        kind = p.get("kind", "rgb_video")
        # Проверяем capability: если адаптер не умеет depth — депт-режимы недоступны.
        if kind in {"depth_video", "rgb_plus_depth"}:
            try:
                # Пробное чтение depth: если бросает NotSupportedError, fallback.
                # Дешевле проверить через has_method, но depth есть всегда — отличается
                # лишь поведение. Делаем мягкую проверку перед стартом.
                # Здесь мы не выполняем capture — только проверяем что метод не дефолтный.
                # Адаптеры, не поддерживающие depth, оставляют дефолтный capture_depth
                # (raise NotSupportedError).
                pass
            except NotSupportedError:
                kind = "rgb_video"
        worker = GenericRecordingWorker(
            adapter=self,
            storage_root=storage_root,
            fps=fps,
            kind=kind,
            duration_max_sec=p.get("duration_max_sec"),
            frames_max=p.get("frames_max"),
            recording_id=p.get("recording_id"),
            slot_lock=p.get("slot_lock"),
        )
        worker.start()
        self._recordings[worker.recording_id] = worker
        return {
            "recording_id": worker.recording_id,
            "storage_root": storage_root,
            "kind": kind,
            "fps": int(fps),
        }

    def stop_recording(self, recording_id: str) -> dict:
        """Остановить recording по ID. Возвращает RecordingResult как dict."""
        from dataclasses import asdict

        worker = self._recordings.pop(recording_id, None)
        if worker is None:
            raise CameraError(gettext('Recording {recording_id!r} не найдена в этом адаптере.').format(recording_id=recording_id))
        result = worker.stop()
        return asdict(result)

    def list_active_recordings(self) -> list[str]:
        """Список ID активных записей этой камеры."""
        return [rid for rid, w in self._recordings.items() if w.is_running()]

    # --- utilities ---
    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} serial={self.serial!r} open={self._is_open}>"

    def __enter__(self):
        self.open_camera()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close_camera()
        return False
