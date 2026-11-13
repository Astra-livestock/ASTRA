"""Live-runner: цикл grab → detect → tick.

Запускается Celery-таской `run_live_session_task` и работает duration_sec_target
секунд. Каждый tick (~500мс) пишет LabLiveTick и публикует JSON в Redis pubsub
для SSE-стрима в браузере.
"""
from __future__ import annotations

import contextlib
import json
import logging
import time
from pathlib import Path

import psutil
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone as dj_tz

from ..models import LabLiveSession, LabLiveTick
from .camera_grab import open_capture
from .runner import _gpu_sample, _load_detector

logger = logging.getLogger(__name__)


def _pubsub_channel(live_session_id) -> str:
    return f"cv_lab:live:{live_session_id}"


def _publish_tick(live_session_id, payload: dict) -> None:
    """Push tick в Redis-cache key (для polling) + опционально pubsub."""
    try:
        cache.set(f"{_pubsub_channel(live_session_id)}:last", payload, 30)
        # Опционально pubsub — если cache backend это redis-py.
        # Используем raw redis client через django-redis API если доступен.
        with contextlib.suppress(Exception):  # noqa: BLE001
            from django_redis import get_redis_connection

            r = get_redis_connection("default")
            r.publish(_pubsub_channel(live_session_id), json.dumps(payload))
    except Exception as exc:  # noqa: BLE001
        logger.warning("publish_tick failed: %s", exc)


def _live_preview_path(live_session_id) -> Path:
    """Путь к JPEG последнего кадра с overlay."""
    media = Path(getattr(settings, "MEDIA_ROOT", "/app/media"))
    p = media / "cv_lab" / "live" / str(live_session_id) / "latest.jpg"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _save_preview_atomic(path: Path, jpeg_bytes: bytes) -> None:
    """Атомарная запись JPEG."""
    tmp = path.with_suffix(".jpg.tmp")
    tmp.write_bytes(jpeg_bytes)
    tmp.replace(path)


def _render_overlay_jpeg(rgb_image, detections) -> bytes:
    """Нарисовать bbox через supervision на RGB-кадре, вернуть JPEG-байты."""

    import cv2

    bgr = cv2.cvtColor(rgb_image, cv2.COLOR_RGB2BGR).copy()
    for det in detections:
        x1, y1, x2, y2 = det.bbox
        cv2.rectangle(bgr, (int(x1), int(y1)), (int(x2), int(y2)), (0, 255, 0), 2)
        label = f"{det.class_name} {det.score:.2f}"
        cv2.putText(
            bgr,
            label,
            (int(x1), max(0, int(y1) - 5)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.4,
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )
    ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return bytes(buf) if ok else b""


def run_live_session(live_session_id) -> dict:
    """Главная функция live-режима. Запускается Celery-таской."""
    session = LabLiveSession.objects.select_related("camera", "model_version", "lab_session").get(
        pk=live_session_id
    )
    if session.status == LabLiveSession.Status.RUNNING:
        return session.summary_json

    session.status = LabLiveSession.Status.RUNNING
    session.started_at = dj_tz.now()
    session.error_message = ""
    session.save(update_fields=["status", "started_at", "error_message"])

    try:
        return _run_inner(session)
    except Exception as exc:  # noqa: BLE001
        logger.exception("LabLiveSession %s failed", live_session_id)
        session.status = LabLiveSession.Status.FAILED
        session.error_message = str(exc)[:5000]
        session.stopped_at = dj_tz.now()
        session.save(update_fields=["status", "error_message", "stopped_at"])
        raise


def _run_inner(session: LabLiveSession) -> dict:
    detector = _load_detector(session.model_version)
    proc = psutil.Process()
    proc.cpu_percent(interval=None)
    preview_path = _live_preview_path(session.id)
    duration = max(1, int(session.duration_sec_target or 60))
    t_start = time.monotonic()
    n_frames = 0
    n_dets = 0
    tick_buffer: list[LabLiveTick] = []

    with open_capture(session.camera) as cap:
        import cv2

        last_publish = 0.0
        while time.monotonic() - t_start < duration:
            ok, frame_bgr = cap.read()
            if not ok or frame_bgr is None:
                time.sleep(0.05)
                continue
            rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
            t0 = time.perf_counter()
            try:
                detections = detector.detect(rgb)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Detect failed: %s", exc)
                detections = []
            latency_ms = (time.perf_counter() - t0) * 1000.0
            n_frames += 1
            n_dets += len(detections)
            confs = [float(d.score) for d in detections]
            avg_conf = (sum(confs) / len(confs)) if confs else 0.0
            fps = 1000.0 / latency_ms if latency_ms > 0 else 0.0

            cpu = proc.cpu_percent(interval=None)
            mem = proc.memory_info().rss / 1024 / 1024
            gpu_pct, vram_mb = _gpu_sample()

            tick = LabLiveTick(
                live_session=session,
                fps_instant=fps,
                latency_ms=latency_ms,
                num_detections=len(detections),
                avg_confidence=avg_conf,
                cpu_pct=cpu,
                gpu_pct=gpu_pct,
                mem_mb=mem,
                vram_mb=vram_mb,
            )
            tick_buffer.append(tick)

            # batch flush + publish каждые 500мс
            now = time.monotonic()
            if (now - last_publish) >= 0.5:
                LabLiveTick.objects.bulk_create(tick_buffer)
                tick_buffer = []
                last_publish = now

                # Сохраним preview-кадр
                try:
                    jpeg = _render_overlay_jpeg(rgb, detections)
                    if jpeg:
                        _save_preview_atomic(preview_path, jpeg)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("preview render failed: %s", exc)

                _publish_tick(
                    session.id,
                    {
                        "ts": time.time(),
                        "fps": fps,
                        "latency_ms": latency_ms,
                        "n_detections": len(detections),
                        "avg_confidence": avg_conf,
                        "cpu_pct": cpu,
                        "gpu_pct": gpu_pct,
                        "mem_mb": mem,
                    },
                )
                # Кнопка «Стоп» в API меняет статус в БД — перечитываем его.
                session.refresh_from_db(fields=["status"])

            if session.status == LabLiveSession.Status.STOPPED:
                break

    if tick_buffer:
        LabLiveTick.objects.bulk_create(tick_buffer)

    session.status = LabLiveSession.Status.STOPPED
    session.stopped_at = dj_tz.now()
    elapsed = time.monotonic() - t_start
    summary = {
        "n_frames": n_frames,
        "n_detections": n_dets,
        "elapsed_sec": elapsed,
        "avg_fps": (n_frames / elapsed) if elapsed > 0 else 0.0,
    }
    session.summary_json = summary
    session.save(update_fields=["status", "stopped_at", "summary_json"])
    return summary
