"""
camera_agent — локальный сервис управления физическими камерами.

Запускается на машине, к которой физически подключены ZED 2i / RealSense D435.
Слушает HTTP API на :8765 и принимает команды от web-backend:
    - GET  /healthz                     — проверка живости.
    - GET  /discovery                   — список физически подключённых камер.
    - POST /cameras/{kind}/{serial}/open  — открыть камеру.
    - POST /cameras/{kind}/{serial}/close — закрыть камеру.
    - POST /cameras/{kind}/{serial}/capture/rgb — RGB-снимок (base64 PNG в ответе).
    - POST /cameras/{kind}/{serial}/capture/depth — depth (NPY в ответе).
    - POST /cameras/{kind}/{serial}/capture/point_cloud_raw — PLY в ответе.

Защищён static-токеном CAMERA_AGENT_TOKEN — тот же, что Django валидирует
в AgentTokenPermission.

Использует stdlib http.server, чтобы не тащить extra-зависимости (FastAPI/uvicorn).
Достаточно для одного-двух одновременных запросов от web; реальная нагрузка
на CV-инференс идёт в Celery web-стороне.
"""
from __future__ import annotations

import base64
import json
import logging
import signal
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.cameras import storage
from apps.cameras.adapters import (
    CameraError,
    CameraManager,
    NotSupportedError,
    SdkUnavailableError,
    list_all_devices,
)

logger = logging.getLogger(__name__)


_manager = CameraManager.instance()
_token = ""


def _check_token(handler: BaseHTTPRequestHandler) -> bool:
    if not _token:
        return False
    provided = handler.headers.get("X-Agent-Token") or ""
    import hmac

    return hmac.compare_digest(provided, _token)


def _json_response(handler: BaseHTTPRequestHandler, code: int, payload: dict) -> None:
    body = json.dumps(payload).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _read_body(handler: BaseHTTPRequestHandler) -> dict:
    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0:
        return {}
    raw = handler.rfile.read(length)
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return {}


class _Handler(BaseHTTPRequestHandler):
    server_version = "FarmIQ-CameraAgent/1.0"

    def log_message(self, fmt, *args):  # noqa: D401
        logger.info("agent " + fmt, *args)

    def _parse(self):
        url = urlparse(self.path)
        return url.path.strip("/").split("/")

    def _auth_or_fail(self) -> bool:
        if not _check_token(self):
            _json_response(self, 401, {"detail": "Invalid or missing X-Agent-Token."})
            return False
        return True

    def do_GET(self):  # noqa: N802 — имя метода задано BaseHTTPRequestHandler (http.server)
        parts = self._parse()
        if parts == ["healthz"]:
            _json_response(self, 200, {"ok": True, "service": "camera-agent"})
            return
        if not self._auth_or_fail():
            return
        if parts == ["discovery"]:
            devices = list_all_devices()
            _json_response(self, 200, {"devices": devices})
            return
        _json_response(self, 404, {"detail": "Not found"})

    def do_POST(self):  # noqa: N802 — имя метода задано BaseHTTPRequestHandler (http.server)
        if not self._auth_or_fail():
            return
        parts = self._parse()
        try:
            if len(parts) == 4 and parts[0] == "cameras" and parts[3] in {"open", "close"}:
                kind, serial, action = parts[1], parts[2], parts[3]
                if action == "open":
                    cfg = _read_body(self)
                    adapter = _manager.open(kind=kind, serial=serial, config=cfg)
                    health = adapter.health_check()
                    _json_response(self, 200, {
                        "ok": True, "is_open": adapter.is_open(),
                        "sdk_loaded": health.sdk_loaded,
                        "last_error": health.last_error,
                    })
                else:
                    _manager.close(kind=kind, serial=serial)
                    _json_response(self, 200, {"ok": True})
                return

            if len(parts) >= 5 and parts[0] == "cameras" and parts[3] == "capture":
                kind, serial, action = parts[1], parts[2], parts[4]
                with _manager.acquire(kind=kind, serial=serial) as adapter:
                    if action == "rgb":
                        frame = adapter.capture_rgb()
                        if frame.rgb is None:
                            _json_response(self, 500, {"detail": "no rgb"})
                            return
                        png = storage.encode_png(frame.rgb)
                        _json_response(self, 200, {
                            "kind": "rgb",
                            "png_base64": base64.b64encode(png).decode("ascii"),
                            "is_mock": frame.is_mock,
                            "metadata": frame.metadata,
                            "intrinsics": frame.intrinsics,
                            "timestamp": frame.timestamp,
                        })
                        return
                    if action == "depth":
                        frame = adapter.capture_depth()
                        if frame.depth is None:
                            _json_response(self, 500, {"detail": "no depth"})
                            return
                        npy = storage.encode_npy(frame.depth)
                        _json_response(self, 200, {
                            "kind": "depth",
                            "npy_base64": base64.b64encode(npy).decode("ascii"),
                            "is_mock": frame.is_mock,
                            "metadata": frame.metadata,
                            "intrinsics": frame.intrinsics,
                            "timestamp": frame.timestamp,
                        })
                        return
                    if action == "point_cloud_raw":
                        frame = adapter.capture_point_cloud_raw()
                        if frame.point_cloud is None:
                            _json_response(self, 500, {"detail": "no point cloud"})
                            return
                        ply = storage.encode_ply_ascii(frame.point_cloud, colors=frame.colors)
                        _json_response(self, 200, {
                            "kind": "point_cloud_raw",
                            "ply_base64": base64.b64encode(ply).decode("ascii"),
                            "num_points": int(frame.point_cloud.shape[0]) if hasattr(frame.point_cloud, "shape") else None,
                            "is_mock": frame.is_mock,
                            "metadata": frame.metadata,
                            "intrinsics": frame.intrinsics,
                            "timestamp": frame.timestamp,
                        })
                        return
                _json_response(self, 400, {"detail": f"unknown capture action {action}"})
                return

            _json_response(self, 404, {"detail": "Not found"})
        except SdkUnavailableError as exc:
            _json_response(self, 503, {"detail": str(exc), "code": "sdk_unavailable"})
        except NotSupportedError as exc:
            _json_response(self, 400, {"detail": str(exc), "code": "not_supported"})
        except CameraError as exc:
            _json_response(self, 500, {"detail": str(exc), "code": "camera_error"})
        except Exception as exc:
            logger.exception("agent error: %s", exc)
            _json_response(self, 500, {"detail": str(exc), "code": "internal"})


class Command(BaseCommand):
    help = "Запустить локальный camera-agent (HTTP API для управления физическими камерами)."

    def add_arguments(self, parser):
        parser.add_argument("--host", default="0.0.0.0")
        parser.add_argument("--port", type=int, default=8765)
        parser.add_argument(
            "--mock-only",
            action="store_true",
            help="Discovery вернёт только mock-устройство (для CI / dev).",
        )

    def handle(self, *args, **opts):
        global _token

        _token = getattr(settings, "CAMERA_AGENT_TOKEN", "") or ""
        if not _token:
            self.stderr.write(self.style.ERROR(
                "CAMERA_AGENT_TOKEN не задан в settings/.env — запуск без токена запрещён."
            ))
            sys.exit(2)

        if opts["mock_only"]:
            # Подсказка: discovery вернёт mock даже если SDK реальных камер
            # не установлено — что и так дефолт.
            pass

        host = opts["host"]
        port = int(opts["port"])
        server = HTTPServer((host, port), _Handler)
        self.stdout.write(self.style.SUCCESS(f"camera-agent listening on http://{host}:{port}"))

        def shutdown(*_a):
            self.stdout.write("Stopping camera-agent…")
            _manager.close_all()
            threading.Thread(target=server.shutdown, daemon=True).start()

        signal.signal(signal.SIGINT, shutdown)
        signal.signal(signal.SIGTERM, shutdown)
        try:
            server.serve_forever()
        finally:
            _manager.close_all()
