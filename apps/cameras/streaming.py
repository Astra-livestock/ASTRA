"""
Real-time streaming endpoints для камер:
    - MJPEG preview (multipart/x-mixed-replace) — для <img src="...">.
    - SSE (text/event-stream) для статусов recording/multi-camera.

Архитектура:
    - Без Django Channels — простой StreamingHttpResponse с генератором.
    - Каждый клиент = один поток. Для production-нагрузки (10+ одновременных
      preview-сессий на одной камере) лучше развернуть отдельный preview-сервис
      и проксировать через nginx.
    - Все стримы ограничены timeout (по умолчанию 5 минут) — иначе зависший
      клиент может удерживать камеру навсегда.
"""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterable
from io import BytesIO

from django.http import (
    HttpResponseForbidden,
    StreamingHttpResponse,
)
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext, gettext_lazy
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from apps.accounts.permissions import TenantPermission

from .adapters import (
    CameraBusyError,
    CameraError,
    CameraManager,
    SdkUnavailableError,
)
from .models import CameraDevice, MultiCameraSession, RecordingSession
from .permissions import CameraAccessPermission

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# MJPEG preview
# ---------------------------------------------------------------------------
_MJPEG_BOUNDARY = "frame"


def _encode_jpeg(rgb_array, quality: int = 70) -> bytes:
    """Конвертировать numpy (H,W,3) RGB → JPEG bytes."""
    from PIL import Image

    if rgb_array is None:
        return b""
    img = Image.fromarray(rgb_array)
    if img.mode != "RGB":
        img = img.convert("RGB")
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=int(quality), optimize=False)
    return buf.getvalue()


def _mjpeg_part(jpeg_bytes: bytes) -> bytes:
    """Один multipart-фрагмент: --boundary headers \\r\\n jpeg \\r\\n."""
    return (
        f"--{_MJPEG_BOUNDARY}\r\n"
        f"Content-Type: image/jpeg\r\n"
        f"Content-Length: {len(jpeg_bytes)}\r\n\r\n"
    ).encode("ascii") + jpeg_bytes + b"\r\n"


def _camera_mjpeg_generator(
    camera: CameraDevice,
    *,
    fps: int = 5,
    quality: int = 70,
    max_duration_sec: int = 300,
    max_frames: int = 5000,
) -> Iterable[bytes]:
    """
    Генератор JPEG-кадров для MJPEG streaming.

    Используем CameraManager + acquire — лок защищает от пересечения с
    одновременными capture/recording. При SDK-ошибке шлём один кадр-плашку
    «нет связи» и завершаем поток.
    """
    manager = CameraManager.instance()
    interval = max(1.0 / max(1, fps), 0.05)
    deadline = time.monotonic() + max_duration_sec
    frame_idx = 0

    try:
        with manager.acquire(camera.kind, camera.serial_number, timeout=2.0) as adapter:
            while True:
                if time.monotonic() > deadline:
                    break
                if frame_idx >= max_frames:
                    break
                try:
                    frame = adapter.get_stream_frame()
                except (CameraError, NotImplementedError) as exc:
                    yield _error_jpeg_part(str(exc))
                    break
                if frame.rgb is None:
                    yield _error_jpeg_part("Empty RGB frame")
                    break
                jpg = _encode_jpeg(frame.rgb, quality=quality)
                if jpg:
                    yield _mjpeg_part(jpg)
                frame_idx += 1
                time.sleep(interval)
    except CameraBusyError:
        yield _error_jpeg_part(gettext("Камера занята другой операцией"))
    except SdkUnavailableError as exc:
        yield _error_jpeg_part(gettext('SDK недоступен: {exc}').format(exc=exc))
    except Exception as exc:
        logger.exception("MJPEG stream failed for camera %s: %s", camera.id, exc)
        yield _error_jpeg_part(gettext('Ошибка стрима: {exc}').format(exc=exc))


def _error_jpeg_part(message: str) -> bytes:
    """Маленький JPEG с текстом ошибки — чтобы UI понял проблему."""
    try:
        from PIL import Image, ImageDraw

        img = Image.new("RGB", (640, 360), (40, 40, 40))
        draw = ImageDraw.Draw(img)
        draw.rectangle((0, 0, 640, 360), outline=(200, 60, 60), width=4)
        draw.text((20, 20), f"PREVIEW ERROR:\n{message[:200]}", fill=(255, 220, 220))
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=60)
        return _mjpeg_part(buf.getvalue())
    except Exception:
        return _mjpeg_part(b"")


@extend_schema(responses={(200, "multipart/x-mixed-replace"): OpenApiTypes.BINARY}, summary=gettext_lazy("MJPEG-превью камеры"))
class CameraMjpegPreviewView(APIView):
    """
    GET /api/cameras/{camera_id}/preview-mjpeg/

    Возвращает поток multipart/x-mixed-replace с JPEG-кадрами.
    Параметры query:
        fps=5            — FPS preview (1..30, default 5)
        quality=70       — JPEG quality (10..95, default 70)
        max_duration=300 — макс длительность в секундах (default 300)
    """

    permission_classes = [IsAuthenticated, TenantPermission, CameraAccessPermission]

    def get(self, request, camera_id):
        camera = get_object_or_404(CameraDevice, pk=camera_id)
        tenant = getattr(request, "tenant", None) or getattr(request.user, "tenant", None)
        if not tenant or camera.tenant_id != tenant.id:
            return HttpResponseForbidden("Access denied.")
        try:
            fps = int(request.query_params.get("fps", 5))
            fps = max(1, min(30, fps))
        except (TypeError, ValueError):
            fps = 5
        try:
            quality = int(request.query_params.get("quality", 70))
            quality = max(10, min(95, quality))
        except (TypeError, ValueError):
            quality = 70
        try:
            max_duration = int(request.query_params.get("max_duration", 300))
            max_duration = max(5, min(3600, max_duration))
        except (TypeError, ValueError):
            max_duration = 300

        generator = _camera_mjpeg_generator(
            camera,
            fps=fps,
            quality=quality,
            max_duration_sec=max_duration,
        )
        resp = StreamingHttpResponse(
            generator,
            content_type=f"multipart/x-mixed-replace; boundary={_MJPEG_BOUNDARY}",
        )
        resp["Cache-Control"] = "no-cache, no-store, must-revalidate"
        resp["Pragma"] = "no-cache"
        resp["Expires"] = "0"
        resp["X-Accel-Buffering"] = "no"  # отключить буферизацию в nginx
        return resp


# ---------------------------------------------------------------------------
# SSE for recording/multi-camera status
# ---------------------------------------------------------------------------
def _sse_event(data: dict, *, event: str | None = None, retry_ms: int | None = None) -> bytes:
    """Один SSE-фрагмент. Поддерживает поле `event:` и `retry:`."""
    parts: list[str] = []
    if event:
        parts.append(f"event: {event}")
    if retry_ms is not None:
        parts.append(f"retry: {retry_ms}")
    parts.append("data: " + json.dumps(data, ensure_ascii=False, default=str))
    return ("\n".join(parts) + "\n\n").encode("utf-8")


def _recording_sse_generator(
    recording: RecordingSession,
    *,
    interval_sec: float = 1.0,
    max_duration_sec: int = 3600,
) -> Iterable[bytes]:
    """SSE-генератор статусов RecordingSession (каждую секунду перечитывает БД)."""
    deadline = time.monotonic() + max_duration_sec
    last_status = None
    while time.monotonic() < deadline:
        try:
            recording.refresh_from_db()
        except RecordingSession.DoesNotExist:
            yield _sse_event({"error": gettext("Запись удалена")}, event="error")
            return
        payload = {
            "id": str(recording.id),
            "status": recording.status,
            "frames_count": recording.frames_count,
            "rgb_frames_count": recording.rgb_frames_count,
            "depth_frames_count": recording.depth_frames_count,
            "fps_actual": recording.fps_actual,
            "duration_sec": recording.duration_sec,
            "started_at": recording.started_at.isoformat() if recording.started_at else None,
            "finished_at": recording.finished_at.isoformat() if recording.finished_at else None,
            "error_message": recording.error_message,
        }
        if recording.status != last_status:
            yield _sse_event(payload, event="status_changed")
            last_status = recording.status
        else:
            yield _sse_event(payload, event="progress")
        # терминальный статус → завершаем
        if recording.status in {
            RecordingSession.Status.COMPLETED,
            RecordingSession.Status.PARTIAL,
            RecordingSession.Status.FAILED,
            RecordingSession.Status.CANCELLED,
        }:
            yield _sse_event(payload, event="finished")
            return
        time.sleep(interval_sec)


def _multi_camera_sse_generator(
    multi: MultiCameraSession,
    *,
    interval_sec: float = 1.5,
    max_duration_sec: int = 3600,
) -> Iterable[bytes]:
    deadline = time.monotonic() + max_duration_sec
    last_status = None
    while time.monotonic() < deadline:
        try:
            multi.refresh_from_db()
        except MultiCameraSession.DoesNotExist:
            yield _sse_event({"error": gettext("Сессия с нескольких камер удалена")}, event="error")
            return
        devices = []
        for link in multi.devices.select_related("camera", "recording").all():
            rec = link.recording
            devices.append({
                "camera_id": str(link.camera_id),
                "camera_name": link.camera.name,
                "camera_kind": link.camera.kind,
                "link_status": link.status,
                "start_offset_ms": link.start_offset_ms,
                "recording_id": str(rec.id) if rec else None,
                "recording_status": rec.status if rec else None,
                "frames_count": rec.frames_count if rec else 0,
                "fps_actual": rec.fps_actual if rec else None,
                "error_message": link.error_message,
            })
        payload = {
            "id": str(multi.id),
            "status": multi.status,
            "mode": multi.mode,
            "sync_mode": multi.sync_mode,
            "started_at": multi.started_at.isoformat() if multi.started_at else None,
            "finished_at": multi.finished_at.isoformat() if multi.finished_at else None,
            "devices": devices,
            "error_message": multi.error_message,
        }
        if multi.status != last_status:
            yield _sse_event(payload, event="status_changed")
            last_status = multi.status
        else:
            yield _sse_event(payload, event="progress")
        if multi.status in {
            MultiCameraSession.Status.COMPLETED,
            MultiCameraSession.Status.PARTIAL,
            MultiCameraSession.Status.FAILED,
            MultiCameraSession.Status.CANCELLED,
        }:
            yield _sse_event(payload, event="finished")
            return
        time.sleep(interval_sec)


@extend_schema(responses={(200, "text/event-stream"): OpenApiTypes.STR}, summary=gettext_lazy("Поток событий (Server-Sent Events)"))
class RecordingSseView(APIView):
    """
    GET /api/recordings/{id}/stream/

    Server-Sent Events. Каждую секунду присылает текущий статус.
    Терминальные статусы → закрытие потока с event:finished.
    """

    permission_classes = [IsAuthenticated, TenantPermission, CameraAccessPermission]

    def get(self, request, recording_id):
        rec = get_object_or_404(RecordingSession, pk=recording_id)
        tenant = getattr(request, "tenant", None) or getattr(request.user, "tenant", None)
        if not tenant or rec.tenant_id != tenant.id:
            return HttpResponseForbidden("Access denied.")
        try:
            interval = float(request.query_params.get("interval", 1.0))
            interval = max(0.5, min(10.0, interval))
        except (TypeError, ValueError):
            interval = 1.0
        try:
            max_duration = int(request.query_params.get("max_duration", 3600))
            max_duration = max(10, min(86400, max_duration))
        except (TypeError, ValueError):
            max_duration = 3600

        gen = _recording_sse_generator(rec, interval_sec=interval, max_duration_sec=max_duration)
        resp = StreamingHttpResponse(gen, content_type="text/event-stream")
        resp["Cache-Control"] = "no-cache"
        resp["X-Accel-Buffering"] = "no"
        return resp


@extend_schema(responses={(200, "text/event-stream"): OpenApiTypes.STR}, summary=gettext_lazy("Поток событий (Server-Sent Events)"))
class MultiCameraSseView(APIView):
    """GET /api/multi-camera-sessions/{id}/stream/ — статус всех камер сразу."""

    permission_classes = [IsAuthenticated, TenantPermission, CameraAccessPermission]

    def get(self, request, multi_id):
        multi = get_object_or_404(MultiCameraSession, pk=multi_id)
        tenant = getattr(request, "tenant", None) or getattr(request.user, "tenant", None)
        if not tenant or multi.tenant_id != tenant.id:
            return HttpResponseForbidden("Access denied.")
        try:
            interval = float(request.query_params.get("interval", 1.5))
            interval = max(0.5, min(10.0, interval))
        except (TypeError, ValueError):
            interval = 1.5
        try:
            max_duration = int(request.query_params.get("max_duration", 3600))
            max_duration = max(10, min(86400, max_duration))
        except (TypeError, ValueError):
            max_duration = 3600

        gen = _multi_camera_sse_generator(multi, interval_sec=interval, max_duration_sec=max_duration)
        resp = StreamingHttpResponse(gen, content_type="text/event-stream")
        resp["Cache-Control"] = "no-cache"
        resp["X-Accel-Buffering"] = "no"
        return resp


@extend_schema(responses={(200, "text/event-stream"): OpenApiTypes.STR}, summary=gettext_lazy("Поток событий (Server-Sent Events)"))
class CameraStatusSseView(APIView):
    """
    GET /api/cameras/{id}/status-stream/

    SSE с текущим status / last_heartbeat_at / last_error камеры.
    Используется UI на странице "Камеры" чтобы видеть онлайн/офлайн в реальном времени.
    """

    permission_classes = [IsAuthenticated, TenantPermission, CameraAccessPermission]

    def get(self, request, camera_id):
        camera = get_object_or_404(CameraDevice, pk=camera_id)
        tenant = getattr(request, "tenant", None) or getattr(request.user, "tenant", None)
        if not tenant or camera.tenant_id != tenant.id:
            return HttpResponseForbidden("Access denied.")

        def gen():
            deadline = time.monotonic() + 600
            last = None
            while time.monotonic() < deadline:
                camera.refresh_from_db()
                payload = {
                    "id": str(camera.id),
                    "status": camera.status,
                    "last_heartbeat_at": camera.last_heartbeat_at.isoformat() if camera.last_heartbeat_at else None,
                    "last_error": camera.last_error,
                    "sdk_version": camera.sdk_version,
                }
                key = (payload["status"], payload["last_heartbeat_at"])
                if key != last:
                    yield _sse_event(payload, event="status_changed")
                    last = key
                else:
                    yield _sse_event(payload, event="heartbeat")
                time.sleep(3.0)

        resp = StreamingHttpResponse(gen(), content_type="text/event-stream")
        resp["Cache-Control"] = "no-cache"
        resp["X-Accel-Buffering"] = "no"
        return resp
