"""
Адаптеры камер.

Доступные адаптеры:
    - MockCameraAdapter         — синтетика, всегда работает (для CI/dev/demo).
    - OpenCVCameraAdapter       — UVC/USB webcam через OpenCV (cv2).
    - RTSPCameraAdapter         — IP-камера по RTSP/HTTP через OpenCV + FFMPEG.
    - RealSenseD435CameraAdapter — Intel RealSense D435/D435i/D455 через pyrealsense2.
    - Zed2iCameraAdapter         — Stereolabs ZED 2i через pyzed.

API:
    - CameraManager.instance() — singleton процесса.
    - list_all_devices() — discovery всех физически подключённых камер.
    - get_adapter_class(kind) — класс адаптера по строковому коду.

SDK-зависимости импортируются лениво. Отсутствие SDK НЕ ломает импорт модуля
или migrate команды — только сам адаптер бросит SdkUnavailableError при попытке
открыть устройство.

Все адаптеры поддерживают recording через _recording.GenericRecordingWorker.
"""
from ._recording import GenericRecordingWorker, RecordingResult
from .base import (
    BaseCameraAdapter,
    CameraBusyError,
    CameraError,
    CameraNotConnectedError,
    DeviceInfo,
    Frame,
    HealthStatus,
    NotSupportedError,
    SdkUnavailableError,
)
from .manager import (
    DISCOVERY_ADAPTERS,
    KIND_TO_ADAPTER,
    CameraManager,
    get_adapter_class,
    list_all_devices,
)
from .mock import MockCameraAdapter
from .opencv_webcam import OpenCVCameraAdapter
from .realsense import RealSenseD435CameraAdapter
from .rtsp import RTSPCameraAdapter
from .zed2i import Zed2iCameraAdapter

__all__ = [
    "BaseCameraAdapter",
    "MockCameraAdapter",
    "OpenCVCameraAdapter",
    "RTSPCameraAdapter",
    "RealSenseD435CameraAdapter",
    "Zed2iCameraAdapter",
    "CameraManager",
    "DeviceInfo",
    "Frame",
    "HealthStatus",
    "CameraError",
    "CameraBusyError",
    "CameraNotConnectedError",
    "NotSupportedError",
    "SdkUnavailableError",
    "GenericRecordingWorker",
    "RecordingResult",
    "get_adapter_class",
    "list_all_devices",
    "KIND_TO_ADAPTER",
    "DISCOVERY_ADAPTERS",
]
