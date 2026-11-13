"""Открытие источника кадров камеры для live-сессий лаборатории.

Использует cv2.VideoCapture напрямую — поддерживает USB-индексы, RTSP-URL и
VIDEO_FILE-моки (через camera.config_json["video_file"]).
"""
from __future__ import annotations

import logging
import threading
from contextlib import contextmanager

from django.utils.translation import gettext

from apps.cameras.models import CameraDevice

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_OPEN_CAPS: dict[str, object] = {}


def _resolve_source(camera: CameraDevice):
    """Возвращает аргумент для cv2.VideoCapture: int, str (RTSP) или путь к файлу."""
    cfg = camera.config_json or {}
    if camera.kind == "video_file":
        return cfg.get("video_file") or cfg.get("path")
    if camera.kind == "rtsp":
        return cfg.get("rtsp_url") or cfg.get("url")
    if camera.kind == "webcam":
        return int(cfg.get("device_index", 0))
    # Любое — пытаемся: сначала RTSP url, иначе device_index, иначе video_file.
    for key in ("rtsp_url", "url", "video_file", "path"):
        v = cfg.get(key)
        if v:
            return v
    return int(cfg.get("device_index", 0))


@contextmanager
def open_capture(camera: CameraDevice):
    import cv2

    source = _resolve_source(camera)
    cap = cv2.VideoCapture(source)
    if not cap.isOpened():
        cap.release()
        raise RuntimeError(gettext('Не удалось открыть камеру {camera}: source={source}').format(camera=camera, source=source))
    try:
        yield cap
    finally:
        cap.release()

