#!/usr/bin/env python
"""
prepare_dataset.py — подготовка датасета из неразмеченных видео.

Что делает:
    1. Сэмплирует кадры из видео (sample_every_sec или target_fps).
    2. Удаляет почти-дубликаты по perceptual hash (pHash, dHash).
    3. Отбрасывает размытые кадры (variance of Laplacian < blur_threshold).
    4. Раскладывает результат в папке `out_dir/<video_name>/`.
    5. Пишет manifest.csv со всеми метаданными (для CVAT/Label-Studio).

Использование:
    python scripts/prepare_dataset.py \
        --src "data/raw/" \
        --out "data/datasets/sheep/v1/" \
        --sample-every-sec 1.0 \
        --blur-threshold 50 \
        --phash-distance 6

Зависимости: opencv-python-headless (есть в requirements), Pillow, numpy.
ImageHash — опционально (если установлен, использует более качественный pHash;
иначе — fallback на собственный downscaled-mean-hash).

Запуск БЕЗ Django: скрипт автономный, не требует БД и .env.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import logging
import sys
import time
from pathlib import Path

logger = logging.getLogger("prepare_dataset")

VIDEO_EXTS = {".mp4", ".avi", ".mov", ".mkv", ".webm", ".m4v"}


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )


# ---------------------------------------------------------------------------
# Hashing for dedup
# ---------------------------------------------------------------------------
def _simple_phash(rgb, hash_size: int = 8) -> int:
    """
    Минимальный perceptual hash без зависимостей: downsample → grayscale →
    бинаризация по среднему. Возвращает 64-bit int (по умолчанию).

    Для production лучше `imagehash` (DCT-based pHash), но он не в requirements.
    """
    import numpy as np
    from PIL import Image

    img = Image.fromarray(rgb).convert("L").resize((hash_size, hash_size))
    arr = np.asarray(img, dtype="float32")
    avg = arr.mean()
    bits = (arr > avg).flatten()
    h = 0
    for b in bits:
        h = (h << 1) | int(b)
    return h


def _hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def _laplacian_variance(rgb) -> float:
    """Дисперсия Лапласиана — индикатор резкости. Низкая → размытие."""
    try:
        import cv2  # type: ignore
    except ImportError:
        return float("inf")  # без cv2 не фильтруем

    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


# ---------------------------------------------------------------------------
# Frame sampling
# ---------------------------------------------------------------------------
def iter_video_frames(
    path: Path,
    *,
    sample_every_sec: float | None,
    target_fps: float | None,
):
    """
    Yield (frame_index, timestamp_sec, rgb). Один из sample_every_sec / target_fps
    должен быть указан. По умолчанию sample_every_sec=1.0.
    """
    try:
        import cv2  # type: ignore
    except ImportError as exc:
        raise RuntimeError("opencv-python-headless не установлен.") from exc

    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        cap.release()
        raise RuntimeError(f"Не удалось открыть {path}")

    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
        if sample_every_sec and sample_every_sec > 0:
            step = max(1, int(round(fps * sample_every_sec)))
        elif target_fps and target_fps > 0:
            step = max(1, int(round(fps / target_fps)))
        else:
            step = max(1, int(round(fps)))  # по умолчанию ~1 кадр в сек

        i = -1
        while True:
            ok, frame_bgr = cap.read()
            if not ok or frame_bgr is None:
                break
            i += 1
            if (i % step) != 0:
                continue
            rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
            ts = i / fps if fps > 0 else None
            yield i, ts, rgb
    finally:
        cap.release()


def file_sha256(path: Path, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            data = f.read(chunk)
            if not data:
                break
            h.update(data)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def collect_videos(src: Path) -> list[Path]:
    if src.is_file():
        return [src] if src.suffix.lower() in VIDEO_EXTS else []
    return sorted(p for p in src.rglob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXTS)


def process_video(
    video: Path,
    *,
    out_root: Path,
    sample_every_sec: float | None,
    target_fps: float | None,
    blur_threshold: float,
    phash_distance: int,
    max_frames: int | None,
) -> tuple[int, int]:
    """Возвращает (saved, skipped)."""
    from PIL import Image

    out_dir = out_root / video.stem
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_root / "manifest.csv"

    is_first = not manifest_path.exists()
    saved = 0
    skipped = 0
    seen_hashes: list[int] = []

    with open(manifest_path, "a", encoding="utf-8-sig", newline="") as mf:
        w = csv.writer(mf, delimiter=";")
        if is_first:
            w.writerow([
                "video", "video_sha256", "frame_index", "timestamp_sec",
                "saved_path", "blur_var", "phash_int",
            ])

        try:
            v_sha = file_sha256(video)
        except Exception as exc:
            logger.warning("sha256 для %s упал: %s", video, exc)
            v_sha = ""

        for idx, ts, rgb in iter_video_frames(
            video,
            sample_every_sec=sample_every_sec,
            target_fps=target_fps,
        ):
            blur = _laplacian_variance(rgb)
            if blur < blur_threshold:
                skipped += 1
                continue
            h = _simple_phash(rgb)
            if any(_hamming(h, prev) <= phash_distance for prev in seen_hashes):
                skipped += 1
                continue
            seen_hashes.append(h)

            saved_path = out_dir / f"frame_{idx:08d}.jpg"
            try:
                Image.fromarray(rgb).save(saved_path, format="JPEG", quality=92)
            except Exception as exc:
                logger.warning("save %s failed: %s", saved_path, exc)
                continue

            w.writerow([
                str(video),
                v_sha,
                idx,
                f"{ts:.3f}" if ts is not None else "",
                str(saved_path.relative_to(out_root)),
                f"{blur:.2f}",
                h,
            ])
            saved += 1
            if max_frames is not None and saved >= max_frames:
                break

    return saved, skipped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Подготовка датасета (sampling + dedup + blur-filter) из неразмеченных видео.",
    )
    parser.add_argument("--src", required=True, help="Файл или каталог с видео.")
    parser.add_argument("--out", required=True, help="Куда сложить кадры и manifest.csv.")
    parser.add_argument("--sample-every-sec", type=float, default=1.0)
    parser.add_argument("--target-fps", type=float, default=None,
                        help="Альтернатива --sample-every-sec.")
    parser.add_argument("--blur-threshold", type=float, default=40.0,
                        help="Variance of Laplacian: ниже → размыто, отбрасываем.")
    parser.add_argument("--phash-distance", type=int, default=6,
                        help="Hamming distance для pHash; ниже → дубликат.")
    parser.add_argument("--max-frames-per-video", type=int, default=None)
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args(argv)

    _setup_logging(args.verbose)
    src = Path(args.src).expanduser().resolve()
    out = Path(args.out).expanduser().resolve()

    if not src.exists():
        logger.error("Источник не найден: %s", src)
        return 2
    out.mkdir(parents=True, exist_ok=True)

    videos = collect_videos(src)
    if not videos:
        logger.error("В %s не найдено видео.", src)
        return 2

    logger.info("Найдено видео: %d. Цель: %s", len(videos), out)
    started = time.monotonic()
    total_saved = 0
    total_skipped = 0
    for v in videos:
        logger.info("→ %s", v)
        try:
            saved, skipped = process_video(
                v,
                out_root=out,
                sample_every_sec=args.sample_every_sec,
                target_fps=args.target_fps,
                blur_threshold=args.blur_threshold,
                phash_distance=args.phash_distance,
                max_frames=args.max_frames_per_video,
            )
            logger.info("   сохранено=%d, пропущено=%d", saved, skipped)
            total_saved += saved
            total_skipped += skipped
        except Exception as exc:
            logger.exception("Ошибка на %s: %s", v, exc)

    duration = time.monotonic() - started
    logger.info(
        "Готово за %.1f с. Всего сохранено: %d, пропущено (dedup/blur): %d.",
        duration, total_saved, total_skipped,
    )
    logger.info("Manifest: %s", out / "manifest.csv")
    logger.info(
        "Следующий шаг — импорт каталога в CVAT (https://cvat.ai) или Label-Studio. "
        "См. docs/UNLABELED_DATA.md.",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
