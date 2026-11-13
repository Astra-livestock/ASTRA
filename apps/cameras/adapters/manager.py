"""
CameraManager — реестр живых адаптеров.

Зачем:
    1. Открытый ZED/RealSense pipeline нельзя повторно открыть из другого
       процесса — нужно держать singleton на процесс camera-agent.
    2. Защищает от двух параллельных операций над одной камерой через
       threading.RLock.
    3. Позволяет UI спросить «какие камеры физически есть прямо сейчас»
       (через list_all_devices).
"""
from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterable

from django.utils.translation import gettext

from .base import (
    BaseCameraAdapter,
    CameraError,
    DeviceInfo,
    NotSupportedError,
)
from .mock import MockCameraAdapter
from .opencv_webcam import OpenCVCameraAdapter
from .realsense import RealSenseD435CameraAdapter
from .rtsp import RTSPCameraAdapter
from .video_file import VideoFileCameraAdapter
from .zed2i import Zed2iCameraAdapter

# Маппинг CameraDevice.Kind → класс адаптера.
KIND_TO_ADAPTER: dict[str, type[BaseCameraAdapter]] = {
    "mock": MockCameraAdapter,
    "realsense_d435": RealSenseD435CameraAdapter,
    "realsense_d435i": RealSenseD435CameraAdapter,
    "realsense_d455": RealSenseD435CameraAdapter,
    "zed_2i": Zed2iCameraAdapter,
    "webcam": OpenCVCameraAdapter,
    "rtsp": RTSPCameraAdapter,
    # Demo-источник: локальный видеофайл, читается в цикле. Безопасен для показа
    # без реальной камеры. См. apps/cameras/adapters/video_file.py.
    "video_file": VideoFileCameraAdapter,
}


# Адаптеры, которые опрашиваются при discovery.
# RTSP-discovery невозможно без ONVIF — поэтому RTSPCameraAdapter не в списке;
# но он остаётся в KIND_TO_ADAPTER для ручной регистрации.
DISCOVERY_ADAPTERS: list[type[BaseCameraAdapter]] = [
    MockCameraAdapter,
    OpenCVCameraAdapter,
    RealSenseD435CameraAdapter,
    Zed2iCameraAdapter,
]


def get_adapter_class(kind: str) -> type[BaseCameraAdapter]:
    """Класс адаптера по строковому коду kind."""
    cls = KIND_TO_ADAPTER.get(kind)
    if cls is None:
        raise NotSupportedError(gettext("Нет адаптера для типа камеры '{kind}'.").format(kind=kind))
    return cls


def list_all_devices(include_mock: bool | None = None) -> list[dict]:
    """
    Опрашивает все доступные SDK и возвращает плоский список словарей.

    include_mock: True → всегда включает mock-устройство.
                  False → не включает.
                  None  → как в settings.CAMERA_AGENT_ALLOW_MOCK (по умолчанию True).
    """
    from django.conf import settings

    if include_mock is None:
        include_mock = bool(getattr(settings, "CAMERA_AGENT_ALLOW_MOCK", True))

    results: list[dict] = []
    for adapter_cls in DISCOVERY_ADAPTERS:
        if adapter_cls is MockCameraAdapter and not include_mock:
            continue
        try:
            sdk_ok = adapter_cls.is_sdk_available()
        except Exception:
            sdk_ok = False
        if not sdk_ok:
            results.append({
                "kind": adapter_cls.KIND,
                "serial": "",
                "sdk_available": False,
                "model_name": "",
                "supports_rgb": False,
                "supports_depth": False,
                "supports_point_cloud": False,
                "supports_imu": False,
            })
            continue
        try:
            devices: Iterable[DeviceInfo] = adapter_cls.list_devices()
        except Exception as exc:
            results.append({
                "kind": adapter_cls.KIND,
                "serial": "",
                "sdk_available": True,
                "error": f"discovery failed: {exc}",
                "model_name": "",
                "supports_rgb": False,
                "supports_depth": False,
                "supports_point_cloud": False,
                "supports_imu": False,
            })
            continue

        for dev in devices:
            results.append({
                "kind": dev.kind,
                "serial": dev.serial,
                "model_name": dev.model_name,
                "sdk_version": dev.sdk_version,
                "firmware_version": dev.firmware_version,
                "sdk_available": True,
                "supports_rgb": dev.supports_rgb,
                "supports_depth": dev.supports_depth,
                "supports_point_cloud": dev.supports_point_cloud,
                "supports_imu": dev.supports_imu,
                "extra": dev.extra or {},
            })
    return results


class _Slot:
    """Один слот менеджера: адаптер + lock."""

    __slots__ = ("adapter", "lock", "kind", "key")

    def __init__(self, adapter: BaseCameraAdapter, kind: str, key: str):
        self.adapter = adapter
        self.lock = threading.RLock()
        self.kind = kind
        self.key = key


class CameraManager:
    """Singleton-менеджер активных адаптеров (per process)."""

    _instance: CameraManager | None = None
    _instance_lock = threading.Lock()

    def __init__(self) -> None:
        self._slots: dict[str, _Slot] = {}
        self._slots_lock = threading.Lock()

    # singleton
    @classmethod
    def instance(cls) -> CameraManager:
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    # --- key helpers ---
    @staticmethod
    def _key(kind: str, serial: str) -> str:
        return f"{kind}:{serial or 'default'}"

    # --- open / close ---
    def open(self, kind: str, serial: str = "", config: dict | None = None) -> BaseCameraAdapter:
        """
        Открыть камеру (или вернуть уже открытую). Защищено locks: повторный
        open той же камеры быстрый, разных — не блокирует друг друга.
        """
        adapter_cls = get_adapter_class(kind)
        key = self._key(kind, serial)
        with self._slots_lock:
            slot = self._slots.get(key)
            if slot is None:
                adapter = adapter_cls(serial=serial, config=config or {})
                slot = _Slot(adapter, kind=kind, key=key)
                self._slots[key] = slot
        # Уже открытая камера: не ждём slot.lock — его может держать запись или
        # снимок, а таймаут ожидания задаёт вызывающий (acquire(timeout=...)).
        if slot.adapter.is_open():
            return slot.adapter
        # Открытие выполняем под slot.lock — потенциально долгая операция.
        with slot.lock:
            if not slot.adapter.is_open():
                slot.adapter.open_camera()
        return slot.adapter

    def close(self, kind: str, serial: str = "") -> None:
        key = self._key(kind, serial)
        with self._slots_lock:
            slot = self._slots.pop(key, None)
        if slot is None:
            return
        with slot.lock:
            with contextlib.suppress(Exception):
                slot.adapter.close_camera()
    def close_all(self) -> None:
        with self._slots_lock:
            slots = list(self._slots.values())
            self._slots.clear()
        for slot in slots:
            with slot.lock:
                with contextlib.suppress(Exception):
                    slot.adapter.close_camera()
    def get_lock(self, kind: str, serial: str = "") -> threading.RLock:
        """Lock для конкретной камеры. Используется для exclusive операций."""
        key = self._key(kind, serial)
        with self._slots_lock:
            slot = self._slots.get(key)
            if slot is None:
                raise CameraError(gettext('Камера {key} не открыта.').format(key=key))
            return slot.lock

    def acquire(self, kind: str, serial: str = "", timeout: float | None = None):
        """
        Контекстный менеджер: получает lock и возвращает адаптер.

        Пример:
            with manager.acquire("realsense_d435", "...") as adapter:
                frame = adapter.capture_rgb()
        """

        manager = self
        adapter = manager.open(kind, serial)
        slot_lock = manager.get_lock(kind, serial)

        class _AcquireCtx:
            def __enter__(self_inner):  # noqa: N805 — вложенный ctx-manager, имя self занято внешним методом
                acquired = slot_lock.acquire(timeout=timeout if timeout is not None else -1)
                if not acquired:
                    from .base import CameraBusyError

                    raise CameraBusyError(gettext('Камера {kind}/{serial} занята.').format(kind=kind, serial=serial))
                return adapter

            def __exit__(self_inner, exc_type, exc, tb):  # noqa: N805
                slot_lock.release()
                return False

        return _AcquireCtx()

    # --- diagnostics ---
    def list_open(self) -> list[dict]:
        with self._slots_lock:
            return [
                {"kind": s.kind, "serial": s.adapter.serial, "open": s.adapter.is_open()}
                for s in self._slots.values()
            ]


__all__ = [
    "KIND_TO_ADAPTER",
    "DISCOVERY_ADAPTERS",
    "CameraManager",
    "get_adapter_class",
    "list_all_devices",
]
