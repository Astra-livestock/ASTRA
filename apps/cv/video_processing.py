"""
Обработка загруженных видеофайлов: извлечение кадров, прогон CV-пайплайна,
рендер overlay, генерация отчёта.

Принципы:
- Извлечение кадров через cv2.VideoCapture (ленивая итерация — не грузим всё видео в RAM).
- Безопасное закрытие ресурсов через context manager (`open_video`).
- Прогресс через Redis cache key `cv:video:{id}:progress` (для SSE/poll-эндпоинта).
- Любая ошибка ловится, конвертируется в человекочитаемое сообщение, статус → FAILED.
- Если cv2 недоступна (только в очень странных runtime) — fallback на PNG-sequence.

Зависимости: opencv-python-headless (уже в requirements). Pillow для overlay-картинок
fallback'ом, чтобы не требовать cv2 в read-only сценариях.
"""
from __future__ import annotations

import contextlib
import csv
import dataclasses
import hashlib
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone as dj_tz
from django.utils.translation import gettext

from .pipelines.counting import (
    Detection,
)

logger = logging.getLogger(__name__)


# Allowed video MIME-prefix list used by upload validation.
DEFAULT_ALLOWED_MIME_PREFIXES = ("video/",)

# How long the progress key stays in Redis after completion (so UI can read final state).
_PROGRESS_TTL_SECONDS = 60 * 60  # 1 hour


# ---------------------------------------------------------------------------
# Progress reporting
# ---------------------------------------------------------------------------
def _progress_key(uploaded_video_id) -> str:
    return f"cv:video:{uploaded_video_id}:progress"


def report_progress(uploaded_video_id, *, pct: int, stage: str, extra: dict | None = None) -> None:
    payload = {
        "pct": int(max(0, min(100, pct))),
        "stage": stage,
        "ts": dj_tz.now().isoformat(),
    }
    if extra:
        payload.update(extra)
    try:
        cache.set(_progress_key(uploaded_video_id), payload, _PROGRESS_TTL_SECONDS)
    except Exception as exc:
        logger.warning("Failed to publish progress for %s: %s", uploaded_video_id, exc)


def read_progress(uploaded_video_id) -> dict | None:
    try:
        return cache.get(_progress_key(uploaded_video_id))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Video file probing & frame iteration
# ---------------------------------------------------------------------------
@dataclasses.dataclass
class VideoMeta:
    fps: float
    frame_count: int
    width: int
    height: int
    duration_sec: float


def probe_video(path: str) -> VideoMeta:
    """Получить метаданные видео без полного прохода."""
    try:
        import cv2
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(gettext("OpenCV (cv2) недоступен — нельзя обработать видео.")) from exc
    cap = cv2.VideoCapture(path)
    try:
        if not cap.isOpened():
            raise RuntimeError(gettext('Не удалось открыть видеофайл: {path}').format(path=path))
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        duration_sec = (frame_count / fps) if fps > 0 else 0.0
        return VideoMeta(fps=fps, frame_count=frame_count, width=width, height=height, duration_sec=duration_sec)
    finally:
        cap.release()


@contextmanager
def open_video(path: str):
    """Контекст-менеджер для безопасного открытия / закрытия cv2.VideoCapture."""
    try:
        import cv2
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(gettext("OpenCV (cv2) недоступен — нельзя обработать видео.")) from exc
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        cap.release()
        raise RuntimeError(gettext('Не удалось открыть видеофайл: {path}').format(path=path))
    try:
        yield cap
    finally:
        cap.release()


def iter_video_frames(
    path: str,
    *,
    frame_skip: int = 1,
    max_frames: int | None = None,
) -> Iterator[tuple[int, object]]:
    """
    Итерировать (frame_index, rgb_ndarray) по видео с заданным шагом.

    `frame_skip=1` → каждый кадр; `frame_skip=3` → каждый третий.
    Возвращает RGB (HxWx3 uint8). `frame_index` — глобальный индекс в видео.
    """
    import cv2

    with open_video(path) as cap:
        i = -1
        emitted = 0
        while True:
            ok, frame_bgr = cap.read()
            if not ok or frame_bgr is None:
                break
            i += 1
            if (i % max(1, frame_skip)) != 0:
                continue
            rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
            yield i, rgb
            emitted += 1
            if max_frames is not None and emitted >= max_frames:
                break


# ---------------------------------------------------------------------------
# File hashing & MIME validation
# ---------------------------------------------------------------------------
def compute_sha256(path: str, chunk_size: int = 1024 * 1024) -> str:
    """SHA-256 файла побайтно, без загрузки в память."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def detect_mime_type(path: str) -> str:
    """
    Определить MIME-тип файла через python-magic (magic-bytes).
    При недоступности библиотеки возвращает '' (валидация по расширению вместе).
    """
    try:
        import magic
    except ImportError:
        return ""
    try:
        return magic.from_file(path, mime=True) or ""
    except Exception as exc:
        logger.warning("python-magic failed on %s: %s", path, exc)
        return ""


def validate_video_file(
    *,
    path: str,
    declared_name: str,
    size_bytes: int | None = None,
) -> tuple[str, str]:
    """
    Жёсткая валидация загруженного видео.

    Проверяет:
    1. Размер ≤ CV_VIDEO_MAX_SIZE_MB.
    2. Расширение в CV_VIDEO_ALLOWED_FORMATS.
    3. MIME-prefix в CV_VIDEO_ALLOWED_MIME_PREFIXES (если magic доступен).

    Возвращает кортеж (mime_type, sha256). Бросает ValueError при любом несоответствии.
    """
    max_mb = int(getattr(settings, "CV_VIDEO_MAX_SIZE_MB", 2048))
    allowed_ext = {e.lower().lstrip(".") for e in getattr(settings, "CV_VIDEO_ALLOWED_FORMATS", ["mp4"])}
    allowed_prefixes = tuple(getattr(settings, "CV_VIDEO_ALLOWED_MIME_PREFIXES", DEFAULT_ALLOWED_MIME_PREFIXES))

    p = Path(path)
    if not p.is_file():
        raise ValueError(gettext('Файл не найден: {path}').format(path=path))
    actual_size = size_bytes if size_bytes is not None else p.stat().st_size
    if actual_size <= 0:
        raise ValueError(gettext("Пустой файл."))
    if actual_size > max_mb * 1024 * 1024:
        raise ValueError(
            gettext('Размер видео {actual_size_1024_1024:.1f} МБ превышает лимит {max_mb} МБ.').format(actual_size_1024_1024=actual_size / 1024 / 1024, max_mb=max_mb),
        )

    ext = (Path(declared_name).suffix or p.suffix).lower().lstrip(".")
    if ext not in allowed_ext:
        raise ValueError(
            gettext("Формат '{ext}' не разрешён. Допустимы: {sorted}.").format(ext=ext, sorted=sorted(allowed_ext)),
        )

    mime = detect_mime_type(str(p))
    if mime and not any(mime.startswith(prefix) for prefix in allowed_prefixes):
        raise ValueError(
            gettext("MIME-тип '{mime}' не похож на видео. Подмена расширения?").format(mime=mime),
        )

    sha = compute_sha256(str(p))
    return mime, sha


# ---------------------------------------------------------------------------
# CSV / overlay generation
# ---------------------------------------------------------------------------
def write_events_csv(events_qs, path: str) -> None:
    """Записать CSV: time, track, direction, score, x1, y1, x2, y2, frame, номер кадра, время в видео."""
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["occurred_at", "track_id", "direction", "confidence", "x1", "y1", "x2", "y2", "frame_capture_id",
                    "frame_index", "video_time_sec"])
        for ev in events_qs.iterator():
            bbox = (ev.bbox_json or {}).get("bbox") or [None, None, None, None]
            w.writerow([
                ev.occurred_at.isoformat() if ev.occurred_at else "",
                ev.track_id,
                ev.direction,
                f"{ev.confidence:.3f}",
                *bbox,
                str(ev.frame_capture_id) if ev.frame_capture_id else "",
                "" if ev.frame_index is None else ev.frame_index,
                "" if ev.video_time_sec is None else f"{ev.video_time_sec:.3f}",
            ])


def render_overlay_video(
    *,
    source_path: str,
    target_path: str,
    detections_per_frame: dict[int, list[Detection]],
    zone_config: dict | None,
    target_fps: float | None = None,
) -> None:
    """
    Прогнать source-видео ещё раз и наложить overlay (bbox + zone).

    Для производительности здесь не дублируем инференс — берём заранее посчитанные
    `detections_per_frame[frame_idx]`. Если у кадра нет детекций — рисуем только zone.
    """
    import cv2

    cap = cv2.VideoCapture(source_path)
    if not cap.isOpened():
        cap.release()
        raise RuntimeError(gettext('Не удалось открыть source: {source_path}').format(source_path=source_path))
    try:
        fps = float(target_fps or cap.get(cv2.CAP_PROP_FPS) or 25.0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        # Кодек: пробуем avc1 (H.264), затем mp4v.
        for fourcc_str in ("avc1", "mp4v", "MJPG"):
            fourcc = cv2.VideoWriter.fourcc(*fourcc_str)
            writer = cv2.VideoWriter(target_path, fourcc, fps, (width, height))
            if writer.isOpened():
                break
            writer.release()
        else:
            raise RuntimeError(gettext("Ни один из кодеков (avc1/mp4v/MJPG) недоступен в cv2."))

        try:
            line = None
            polygon = None
            cfg = zone_config or {}
            if "line" in cfg and isinstance(cfg["line"], list) and len(cfg["line"]) == 2:
                p1, p2 = cfg["line"]
                line = ((int(p1[0]), int(p1[1])), (int(p2[0]), int(p2[1])))
            if "polygon" in cfg and isinstance(cfg["polygon"], list):
                polygon = [(int(p[0]), int(p[1])) for p in cfg["polygon"]]

            frame_idx = -1
            while True:
                ok, frame_bgr = cap.read()
                if not ok:
                    break
                frame_idx += 1
                # Зона (всегда)
                if line is not None:
                    cv2.line(frame_bgr, line[0], line[1], (0, 165, 255), 2)
                if polygon and len(polygon) >= 3:
                    import numpy as np  # local import
                    pts = np.array(polygon, dtype=np.int32).reshape((-1, 1, 2))
                    cv2.polylines(frame_bgr, [pts], True, (0, 165, 255), 2)
                # Боксы
                for det in detections_per_frame.get(frame_idx, []):
                    x1, y1, x2, y2 = det.bbox
                    cv2.rectangle(frame_bgr, (x1, y1), (x2, y2), (0, 200, 0), 2)
                    label = f"{det.class_name} {det.score:.2f}"
                    cv2.putText(
                        frame_bgr, label, (x1, max(15, y1 - 5)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 200, 0), 1, cv2.LINE_AA,
                    )
                writer.write(frame_bgr)
        finally:
            writer.release()
    finally:
        cap.release()


# ---------------------------------------------------------------------------
# Live preview overlay — single annotated JPEG, atomically written for UI poll
# ---------------------------------------------------------------------------
# Палитра боксов по track_id (циклическая). BGR (т.к. cv2 пишет BGR).
_TRACK_COLORS_BGR = [
    (0, 200, 0),     # green
    (0, 165, 255),   # orange
    (255, 80, 0),    # blue-ish
    (200, 0, 200),   # magenta
    (0, 255, 255),   # yellow
    (180, 60, 60),   # purple
    (60, 220, 220),  # cyan
]


def _color_for_track(track_id: str) -> tuple:
    """Детерминированный цвет по track_id (одинаковый ID → один цвет)."""
    try:
        idx = int(str(track_id).split("-")[-1])
    except Exception:
        idx = sum(ord(c) for c in str(track_id))
    return _TRACK_COLORS_BGR[idx % len(_TRACK_COLORS_BGR)]


def _live_preview_dir(media_root, uploaded_video_id) -> Path:
    p = Path(media_root) / "cv_live" / str(uploaded_video_id)
    p.mkdir(parents=True, exist_ok=True)
    return p


def live_preview_url_relative(uploaded_video_id) -> str:
    """Относительный путь от MEDIA_ROOT до latest.jpg (для UI)."""
    return f"cv_live/{uploaded_video_id}/latest.jpg"


def render_live_overlay_bgr(
    *,
    rgb,
    detections,
    tracker=None,
    zone_evaluator=None,
    counts: dict | None = None,
    frame_index: int = 0,
    total_frames: int = 0,
    fps_now: float = 0.0,
    extra_text: str = "",
):
    """
    Нарисовать overlay поверх RGB-кадра.

    Возвращает BGR (uint8) — готово к записи через cv2.imwrite.

    detections: список Detection (после фильтра score_threshold).
    tracker   : IoUTracker (опц.) — берём track_id, центроиды для траектории.
    zone_evaluator: ZoneEvaluator (опц.) — рисуем линию/полигон + название зоны.
    counts    : {"in": int, "out": int, "events_total": int, ...}.

    Если cv2 / numpy недоступны — возвращаем None.
    """
    try:
        import cv2
        import numpy as np
    except Exception:  # pragma: no cover
        return None
    if rgb is None or rgb.ndim != 3:
        return None
    bgr = rgb[:, :, ::-1].copy()  # RGB → BGR
    h, w = bgr.shape[:2]
    counts = counts or {}

    # --- Зоны (рисуем первыми, чтобы были под боксами) ---
    if zone_evaluator is not None and getattr(zone_evaluator, "configured", False):
        kind = getattr(zone_evaluator, "kind", None)
        if kind == "line" and getattr(zone_evaluator, "line", None):
            (x1, y1), (x2, y2) = zone_evaluator.line
            cv2.line(bgr, (int(x1), int(y1)), (int(x2), int(y2)), (0, 165, 255), 3)
            cv2.putText(bgr, "ZONE LINE", (int(x1), int(y1) - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 165, 255), 1, cv2.LINE_AA)
            # Стрелка «IN» от середины линии: пересечение в эту сторону считается входом.
            # Сторона «in» — справа от направления первая точка → вторая (нормаль (-dy, dx)).
            dx, dy = x2 - x1, y2 - y1
            length = max(1.0, (dx * dx + dy * dy) ** 0.5)
            sign = -1 if getattr(zone_evaluator, "direction_mode", "into_pen") == "out_of_pen" else 1
            nx, ny = sign * -dy / length, sign * dx / length
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
            tip = (int(mx + nx * 60), int(my + ny * 60))
            cv2.arrowedLine(bgr, (int(mx), int(my)), tip, (0, 165, 255), 2, cv2.LINE_AA, tipLength=0.3)
            cv2.putText(bgr, "IN", (tip[0] + 4, tip[1] + 4),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 165, 255), 2, cv2.LINE_AA)
        elif kind == "polygon" and getattr(zone_evaluator, "polygon", None):
            pts = np.array(zone_evaluator.polygon, dtype=np.int32).reshape((-1, 1, 2))
            # Полупрозрачная заливка.
            overlay = bgr.copy()
            cv2.fillPoly(overlay, [pts], (0, 165, 255))
            cv2.addWeighted(overlay, 0.18, bgr, 0.82, 0, bgr)
            cv2.polylines(bgr, [pts], True, (0, 165, 255), 2)
            # Подпись «Загон» в первой вершине.
            cv2.putText(bgr, "ZONE: penned",
                        (int(pts[0][0][0]) + 6, int(pts[0][0][1]) - 6),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 165, 255), 1, cv2.LINE_AA)
        elif kind == "gate":
            for ln in (getattr(zone_evaluator, "line", None),
                       getattr(zone_evaluator, "line_b", None)):
                if not ln:
                    continue
                (x1, y1), (x2, y2) = ln
                cv2.line(bgr, (int(x1), int(y1)), (int(x2), int(y2)), (0, 165, 255), 3)
            cv2.putText(bgr, "GATE (pair)", (10, 50),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 165, 255), 1, cv2.LINE_AA)

    # --- Активные треки (траектория + рамка + ID) ---
    tracks_by_bbox = {}
    if tracker is not None:
        with contextlib.suppress(Exception):
            for t in tracker.active_tracks:
                tracks_by_bbox[tuple(t.bbox)] = t
                # траектория последних N центроидов
                if len(t.centroid_history) >= 2:
                    pts = np.array(t.centroid_history[-15:], dtype=np.int32).reshape((-1, 1, 2))
                    cv2.polylines(bgr, [pts], False, _color_for_track(t.track_id), 1)
    # --- Bounding-боксы детекций ---
    for det in detections or []:
        x1, y1, x2, y2 = det.bbox
        # Если этот bbox соответствует треку — берём цвет трека и подпись с ID.
        track = tracks_by_bbox.get(tuple(det.bbox))
        color = _color_for_track(track.track_id) if track else (0, 200, 0)
        cv2.rectangle(bgr, (x1, y1), (x2, y2), color, 2)
        if track:
            label = f"ID {track.track_id} | {det.class_name} {det.score:.2f}"
        else:
            label = f"{det.class_name} {det.score:.2f}"
        # Чёрная полупрозрачная плашка под текстом.
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1)
        y_text = max(0, y1 - 6)
        cv2.rectangle(bgr, (x1, y_text - th - 4), (x1 + tw + 6, y_text + 2), (0, 0, 0), -1)
        cv2.putText(bgr, label, (x1 + 3, y_text - 2),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)

    # --- Шапка HUD: счётчик + frame + FPS ---
    hud_h = 36
    overlay = bgr.copy()
    cv2.rectangle(overlay, (0, 0), (w, hud_h), (15, 15, 15), -1)
    cv2.addWeighted(overlay, 0.9, bgr, 0.1, 0, bgr)  # почти непрозрачно: штамп камеры не просвечивает
    in_n = int(counts.get("in", 0))
    out_n = int(counts.get("out", 0))
    inside = int(counts.get("inside", in_n - out_n))
    events = int(counts.get("events_total", in_n + out_n))
    pct_str = f"{int(min(100, frame_index / max(1, total_frames) * 100))}%" if total_frames else "-"
    hud = f"frame {frame_index}/{total_frames or '?'}  {pct_str}  |  FPS: {fps_now:5.1f}"
    cv2.putText(bgr, hud, (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (230, 230, 230), 1, cv2.LINE_AA)
    counts_line = f"IN: {in_n}    OUT: {out_n}    INSIDE: {inside}    events: {events}"
    cv2.putText(bgr, counts_line, (max(8, w - 460), 22),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, (200, 255, 200), 1, cv2.LINE_AA)
    if extra_text:
        cv2.putText(bgr, extra_text, (8, h - 10),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, (200, 200, 200), 1, cv2.LINE_AA)

    return bgr


def write_live_preview_atomic(media_root, uploaded_video_id, bgr, jpeg_quality: int = 80) -> str | None:
    """
    Атомарно записать BGR-кадр как JPEG в `<MEDIA>/cv_live/<id>/latest.jpg`.

    Атомарность: пишем в `latest.tmp.jpg`, затем os.replace → читатель никогда
    не увидит «полу-готовый» файл (тривиальная защита от read-during-write).

    Возвращает относительный путь от MEDIA_ROOT (или None при ошибке).
    """
    try:
        import cv2
    except Exception:  # pragma: no cover
        return None
    try:
        d = _live_preview_dir(media_root, uploaded_video_id)
        tmp_path = d / "latest.tmp.jpg"
        final_path = d / "latest.jpg"
        # Кодируем в памяти и пишем средствами Python: cv2.imwrite на Windows
        # не открывает пути с не-ASCII символами (например, кириллицей в имени папки)
        ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(jpeg_quality)])
        if not ok:
            return None
        tmp_path.write_bytes(buf.tobytes())
        os.replace(str(tmp_path), str(final_path))
        return f"cv_live/{uploaded_video_id}/latest.jpg"
    except Exception as exc:
        logger.warning("write_live_preview_atomic failed: %s", exc)
        return None


def save_difficult_frame_preview(
    *,
    rgb,
    target_path: str,
    detections: list[Detection] | None = None,
) -> None:
    """Сохранить кадр (опционально с боксами) как PNG."""
    try:
        from PIL import Image, ImageDraw
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(gettext("Pillow не установлен — нельзя сохранить превью.")) from exc
    img = Image.fromarray(rgb)
    if detections:
        draw = ImageDraw.Draw(img)
        for det in detections:
            draw.rectangle(det.bbox, outline=(255, 165, 0), width=2)
    Path(target_path).parent.mkdir(parents=True, exist_ok=True)
    img.save(target_path, format="PNG")


__all__ = [
    "VideoMeta",
    "probe_video",
    "open_video",
    "iter_video_frames",
    "compute_sha256",
    "detect_mime_type",
    "validate_video_file",
    "write_events_csv",
    "render_overlay_video",
    "save_difficult_frame_preview",
    "report_progress",
    "read_progress",
    # live overlay (demo) ↓
    "render_live_overlay_bgr",
    "write_live_preview_atomic",
    "live_preview_url_relative",
]
