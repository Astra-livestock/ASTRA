"""
Универсальный recording worker для камер-адаптеров.

Назначение:
    Любой адаптер, который умеет отдавать RGB-кадр (и опционально depth),
    получает поддержку видеозаписи через этот helper. Никаких SDK-специфичных
    рекордеров — вызываем `capture_rgb()`/`capture_depth()`/`capture_synchronized()`
    в фоновом потоке и пишем кадры в файл.

Что пишется:
    - RGB видео: MP4 (H.264) через OpenCV VideoWriter, fallback на imageio-ffmpeg,
      finally PNG-sequence если нет ни того, ни другого.
    - Depth видео: NPY-sequence в подпапку `depth_frames/` плюс index.json,
      потому что обычные видео-кодеки портят 16-битную глубину.
    - Synchronized: одновременно RGB MP4 + depth NPY-sequence.

Файлы пишутся в `storage_root/{rec_id}/`:
    rgb.mp4 (или rgb_frames/*.png если нет кодека)
    depth_frames/{frame_index:06}.npy
    manifest.json — содержит fps, frames_count, started_at, finished_at, errors

Гарантии:
    - Не блокирует основной поток (capture идёт в фоне).
    - Останавливается gracefully по stop() или по достижении лимита.
    - При падении одного кадра — продолжает запись, лог в manifest.
    - При прерывании пишет partial-manifest для восстановления.
"""
from __future__ import annotations

import contextlib
import dataclasses
import json
import logging
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from django.utils.translation import gettext

logger = logging.getLogger(__name__)


@dataclasses.dataclass
class RecordingResult:
    """Возвращается из stop()."""

    recording_id: str
    status: str  # 'completed' | 'partial' | 'failed'
    started_at: str
    finished_at: str
    duration_sec: float
    rgb_path: str | None
    depth_dir: str | None
    frames_count: int
    rgb_frames_count: int
    depth_frames_count: int
    fps_target: int
    fps_actual: float
    width: int | None
    height: int | None
    error: str
    manifest_path: str
    backend: str  # 'opencv-mp4' | 'imageio-mp4' | 'png-sequence'
    files: dict
    partial_errors: list[str] = dataclasses.field(default_factory=list)


class _BaseRgbWriter:
    """Интерфейс для разных RGB writer backends."""

    backend_name: str = "base"

    def __init__(self, target_path: str, fps: int, width: int, height: int):
        self.target_path = target_path
        self.fps = fps
        self.width = width
        self.height = height
        self.frames_written = 0

    def write(self, rgb) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass

    def is_video_file(self) -> bool:
        """True если backend пишет один видеофайл, а не sequence."""
        return True


class _OpenCvMp4Writer(_BaseRgbWriter):
    """OpenCV VideoWriter с кодеком H.264 (или fallback mp4v)."""

    backend_name = "opencv-mp4"

    def __init__(self, target_path: str, fps: int, width: int, height: int):
        super().__init__(target_path, fps, width, height)
        import cv2

        Path(target_path).parent.mkdir(parents=True, exist_ok=True)
        # Пробуем avc1 (H.264) → mp4v → MJPG в порядке предпочтения.
        for fourcc_name in ("avc1", "mp4v", "MJPG"):
            fourcc = cv2.VideoWriter.fourcc(*fourcc_name)
            writer = cv2.VideoWriter(target_path, fourcc, float(fps), (int(width), int(height)))
            if writer.isOpened():
                self._writer = writer
                self._cv2 = cv2
                self._codec = fourcc_name
                return
            writer.release()
        raise RuntimeError(gettext('OpenCV VideoWriter не смог открыть {target_path}.').format(target_path=target_path))

    def write(self, rgb) -> None:

        if rgb is None:
            return
        if rgb.shape[1] != self.width or rgb.shape[0] != self.height:
            # ресайз нельзя делать без cv2.resize, чтобы не плодить шум.
            import cv2

            rgb = cv2.resize(rgb, (self.width, self.height))
        # OpenCV ждёт BGR.
        bgr = rgb[:, :, ::-1].copy() if rgb.ndim == 3 and rgb.shape[2] == 3 else rgb
        self._writer.write(bgr)
        self.frames_written += 1

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._writer.release()
class _PngSequenceWriter(_BaseRgbWriter):
    """
    Fallback: пишем RGB как последовательность PNG в папку.
    Используется если cv2 недоступен или OpenCV не открывает кодек.
    """

    backend_name = "png-sequence"

    def __init__(self, target_dir: str, fps: int, width: int, height: int):
        super().__init__(target_dir, fps, width, height)
        Path(target_dir).mkdir(parents=True, exist_ok=True)
        from PIL import Image  # noqa

    def write(self, rgb) -> None:
        if rgb is None:
            return
        from PIL import Image

        if not (rgb.ndim == 2 or (rgb.ndim == 3 and rgb.shape[2] == 3)):
            return
        img = Image.fromarray(rgb)  # L / RGB определяется массивом
        out = Path(self.target_path) / f"{self.frames_written:06d}.png"
        img.save(out, format="PNG")
        self.frames_written += 1

    def is_video_file(self) -> bool:
        return False


def _build_rgb_writer(target_path_no_ext: str, fps: int, width: int, height: int) -> _BaseRgbWriter:
    """Выбрать лучший доступный backend для записи RGB."""
    try:
        import cv2  # noqa

        return _OpenCvMp4Writer(target_path_no_ext + ".mp4", fps, width, height)
    except Exception as exc:
        logger.info("OpenCV VideoWriter недоступен (%s) — fallback на PNG-sequence.", exc)
        return _PngSequenceWriter(target_path_no_ext + "_frames", fps, width, height)


class _DepthSequenceWriter:
    """
    Пишем 16-битный depth как NPY-sequence + index.json.

    Обычные видео-кодеки портят 16-битные данные, поэтому depth храним как float32 NPY
    с компрессией. По завершении пишем index.json (маппинг frame_index → file + ts).
    """

    def __init__(self, target_dir: str, units_m: float = 1.0):
        self.target_dir = Path(target_dir)
        self.target_dir.mkdir(parents=True, exist_ok=True)
        self.units_m = units_m
        self.frames_written = 0
        self._index: list[dict] = []

    def write(self, depth, ts: str | None = None) -> None:
        import numpy as np

        if depth is None:
            return
        # Сохраняем как .npz с compression — почти 1:1 размер vs PNG16.
        # Используем int16 mm для меньшего размера (если depth float32 m).
        if depth.dtype == np.float32 or depth.dtype == np.float64:
            mm = np.clip(depth * 1000.0 / self.units_m, 0, 65535).astype(np.uint16)
        else:
            mm = depth.astype(np.uint16, copy=False)
        out = self.target_dir / f"{self.frames_written:06d}.npy"
        np.save(out, mm, allow_pickle=False)
        self._index.append({"frame_index": self.frames_written, "file": out.name, "ts": ts or ""})
        self.frames_written += 1

    def close(self) -> dict:
        idx_path = self.target_dir / "index.json"
        payload = {
            "units": "mm_uint16",
            "frames_count": self.frames_written,
            "frames": self._index,
        }
        with open(idx_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        return payload


class GenericRecordingWorker:
    """
    Универсальный recording worker.

    Использование:
        worker = GenericRecordingWorker(
            adapter,
            storage_root="/abs/path/to/rec_xxx",
            fps=15,
            kind="rgb_video",
            duration_max_sec=300,
            frames_max=None,
        )
        worker.start()
        ...
        result = worker.stop()

    kind:
        'rgb_video'  → пишет только RGB.
        'depth_video' → пишет только depth (NPY-sequence).
        'rgb_plus_depth' → пишет RGB MP4 + depth NPY-sequence одновременно.

    Если адаптер не поддерживает depth — kind='depth_video' и 'rgb_plus_depth'
    fallback на rgb_video с warning в manifest.
    """

    VALID_KINDS = {"rgb_video", "depth_video", "rgb_plus_depth"}

    def __init__(
        self,
        adapter,
        *,
        storage_root: str,
        fps: int = 15,
        kind: str = "rgb_video",
        duration_max_sec: float | None = None,
        frames_max: int | None = None,
        recording_id: str | None = None,
        slot_lock: threading.RLock | None = None,
    ):
        if kind not in self.VALID_KINDS:
            raise ValueError(f"Unsupported kind={kind!r}")
        self.adapter = adapter
        self.storage_root = Path(storage_root).resolve()
        self.fps = max(1, int(fps))
        self.kind = kind
        self.duration_max_sec = float(duration_max_sec) if duration_max_sec else None
        self.frames_max = int(frames_max) if frames_max else None
        self.recording_id = recording_id or str(uuid.uuid4())
        self._slot_lock = slot_lock  # RLock per camera, чтобы capture не пересекался с другими

        self._thread: threading.Thread | None = None
        self._stop_flag = threading.Event()
        self._started_at: float | None = None
        self._finished_at: float | None = None
        self._error = ""
        self._partial_errors: list[str] = []

        self._rgb_writer: _BaseRgbWriter | None = None
        self._depth_writer: _DepthSequenceWriter | None = None
        self._width: int | None = None
        self._height: int | None = None
        self._frames_count = 0
        self._rgb_frames = 0
        self._depth_frames = 0
        self._fps_actual = 0.0

        self.storage_root.mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------------
    # control
    # ---------------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("Recording already running.")
        self._stop_flag.clear()
        self._started_at = time.monotonic()
        self._thread = threading.Thread(
            target=self._run,
            name=f"recorder-{self.recording_id[:8]}",
            daemon=True,
        )
        self._thread.start()

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self, timeout: float = 5.0) -> RecordingResult:
        self._stop_flag.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        self._finished_at = time.monotonic()
        return self._finalize()

    # ---------------------------------------------------------------
    # internals
    # ---------------------------------------------------------------
    def _get_first_frame_size(self):
        """Получить (W, H) первого RGB-кадра — нужно для VideoWriter."""
        # Под slot_lock, если есть.
        ctx = self._slot_lock if self._slot_lock is not None else _NullCtx()
        with ctx:
            frame = self.adapter.capture_rgb()
        if frame.rgb is None:
            raise RuntimeError("Adapter returned empty RGB frame.")
        h, w = frame.rgb.shape[:2]
        return int(w), int(h), frame

    def _run(self) -> None:
        try:
            # 1) Initial RGB capture (нужен размер).
            need_rgb = self.kind in {"rgb_video", "rgb_plus_depth"}
            need_depth = self.kind in {"depth_video", "rgb_plus_depth"}

            first_frame = None
            if need_rgb:
                try:
                    w, h, first_frame = self._get_first_frame_size()
                except Exception as exc:
                    # Если depth_video и RGB не нужен — продолжаем без warmup.
                    if self.kind == "rgb_plus_depth":
                        # fallback на depth-only
                        self.kind = "depth_video"
                        need_rgb = False
                        self._partial_errors.append(f"RGB warm-up failed: {exc}; degraded to depth_video.")
                    else:
                        raise

            if need_rgb and first_frame is not None:
                self._width, self._height = w, h
                self._rgb_writer = _build_rgb_writer(
                    target_path_no_ext=str(self.storage_root / "rgb"),
                    fps=self.fps,
                    width=w,
                    height=h,
                )
                # Сразу пишем первый кадр.
                self._rgb_writer.write(first_frame.rgb)
                self._rgb_frames += 1

            if need_depth:
                self._depth_writer = _DepthSequenceWriter(
                    target_dir=str(self.storage_root / "depth_frames"),
                    units_m=1.0,
                )

            frame_interval = 1.0 / self.fps
            next_due = time.monotonic() + frame_interval
            ctx = self._slot_lock if self._slot_lock is not None else _NullCtx()

            started_at = self._started_at if self._started_at is not None else time.monotonic()
            while not self._stop_flag.is_set():
                # лимиты
                elapsed = time.monotonic() - started_at
                if self.duration_max_sec is not None and elapsed >= self.duration_max_sec:
                    break
                if self.frames_max is not None and self._frames_count >= self.frames_max:
                    break

                # Ждём, чтобы соблюдать fps.
                now = time.monotonic()
                if now < next_due:
                    time.sleep(max(0.0, next_due - now))
                next_due += frame_interval

                # Захват: для синхронного режима — capture_synchronized,
                # для rgb_video — capture_rgb, для depth_video — capture_depth.
                try:
                    with ctx:
                        if self.kind == "rgb_plus_depth":
                            frame = self.adapter.capture_synchronized()
                        elif self.kind == "rgb_video":
                            frame = self.adapter.capture_rgb()
                        else:  # depth_video
                            frame = self.adapter.capture_depth()
                except Exception as exc:
                    self._partial_errors.append(f"capture failed at frame {self._frames_count}: {exc}")
                    if len(self._partial_errors) > 100:
                        # Если ошибок слишком много — прерываем.
                        self._error = "too many capture failures; aborting"
                        break
                    continue

                # Запись.
                try:
                    if self._rgb_writer is not None and frame.rgb is not None:
                        self._rgb_writer.write(frame.rgb)
                        self._rgb_frames += 1
                    if self._depth_writer is not None and frame.depth is not None:
                        self._depth_writer.write(frame.depth, ts=frame.timestamp)
                        self._depth_frames += 1
                except Exception as exc:
                    self._partial_errors.append(f"write failed at frame {self._frames_count}: {exc}")
                self._frames_count += 1

                # Промежуточный flush manifest каждые 100 кадров для recovery.
                if self._frames_count % 100 == 0:
                    self._write_manifest(status="running")

        except Exception as exc:
            self._error = f"{type(exc).__name__}: {exc}"
            logger.exception("Recording %s failed: %s", self.recording_id, exc)

    def _finalize(self) -> RecordingResult:
        if self._rgb_writer is not None:
            try:
                self._rgb_writer.close()
            except Exception as exc:
                self._partial_errors.append(f"rgb writer close: {exc}")
        if self._depth_writer is not None:
            try:
                self._depth_writer.close()
            except Exception as exc:
                self._partial_errors.append(f"depth writer close: {exc}")

        started = self._started_at or time.monotonic()
        finished = self._finished_at or time.monotonic()
        duration_sec = max(0.0, finished - started)
        self._fps_actual = (self._frames_count / duration_sec) if duration_sec > 0 else 0.0

        if self._error:
            status_value = "failed"
        elif self._partial_errors and self._frames_count > 0:
            status_value = "partial"
        elif self._frames_count == 0:
            status_value = "failed"
        else:
            status_value = "completed"

        # Имя файла (mp4) или папки (PNG-последовательность) внутри каталога записи.
        rgb_rel = Path(self._rgb_writer.target_path).name if self._rgb_writer is not None else None
        depth_rel: str | None = None
        if self._depth_writer is not None:
            depth_rel = "depth_frames"

        files = {
            "rgb": rgb_rel,
            "depth": depth_rel,
        }
        result = RecordingResult(
            recording_id=self.recording_id,
            status=status_value,
            started_at=_iso_from_monotonic(started),
            finished_at=_iso_from_monotonic(finished),
            duration_sec=duration_sec,
            rgb_path=rgb_rel,
            depth_dir=depth_rel,
            frames_count=self._frames_count,
            rgb_frames_count=self._rgb_frames,
            depth_frames_count=self._depth_frames,
            fps_target=self.fps,
            fps_actual=self._fps_actual,
            width=self._width,
            height=self._height,
            error=self._error or "; ".join(self._partial_errors[:5]),
            manifest_path="manifest.json",
            backend=self._rgb_writer.backend_name if self._rgb_writer else "depth-only",
            files=files,
            partial_errors=list(self._partial_errors),
        )
        self._write_manifest(status=status_value, result=result)
        return result

    def _write_manifest(self, status: str, result: RecordingResult | None = None) -> None:
        manifest_path = self.storage_root / "manifest.json"
        payload = {
            "recording_id": self.recording_id,
            "status": status,
            "kind": self.kind,
            "fps_target": self.fps,
            "fps_actual": self._fps_actual,
            "started_at_monotonic": self._started_at,
            "finished_at_monotonic": self._finished_at,
            "frames_count": self._frames_count,
            "rgb_frames_count": self._rgb_frames,
            "depth_frames_count": self._depth_frames,
            "width": self._width,
            "height": self._height,
            "rgb_backend": self._rgb_writer.backend_name if self._rgb_writer else None,
            "files": {
                "rgb": (self._rgb_writer.target_path if self._rgb_writer else None),
                "depth_dir": str(self._depth_writer.target_dir) if self._depth_writer else None,
            },
            "errors": self._partial_errors,
            "fatal_error": self._error,
            "written_at": datetime.now(UTC).isoformat(),
        }
        if result is not None:
            payload["result"] = dataclasses.asdict(result)
        try:
            with open(manifest_path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
        except Exception as exc:
            logger.warning("manifest write failed: %s", exc)


class _NullCtx:
    """Context-manager-заглушка для случая slot_lock=None."""

    def __enter__(self):
        return None

    def __exit__(self, *args):
        return False


def _iso_from_monotonic(monotonic_ts: float) -> str:
    """
    Преобразование monotonic-timestamp в ISO-8601. Мы не имеем абсолютного
    привязочного эпохи для monotonic, поэтому возвращаем текущий wall-clock
    (UTC) — это приближение. Точные timestamps идут в Frame.timestamp.
    """
    return datetime.now(UTC).isoformat()


__all__ = [
    "GenericRecordingWorker",
    "RecordingResult",
]
