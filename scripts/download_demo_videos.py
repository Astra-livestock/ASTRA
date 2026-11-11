#!/usr/bin/env python
"""
download_demo_videos.py — скачать legal Pexels-видео для demo-датасета.

Читает `data/demo_videos/sources.csv` и для каждой строки:
  1. пробует direct_mp4_url (HD);
  2. fallback на /download/video/{id}/ Pexels redirect (302 → real CDN URL);
  3. сохраняет в data/demo_videos/raw/<filename>;
  4. опционально проверяет через cv2.VideoCapture, что файл валидный.

Использует только stdlib (urllib, csv) + опционально cv2.

Использование:
    python scripts/download_demo_videos.py
    python scripts/download_demo_videos.py --out path/to/dir --probe
    python scripts/download_demo_videos.py --only pexels_854929,pexels_14350944
    python scripts/download_demo_videos.py --skip-existing
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import logging
import socket
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

logger = logging.getLogger("download_demo_videos")

USER_AGENT = "FarmIQ-Demo-Downloader/1.0 (https://github.com/; legal stock video download)"
CHUNK = 1024 * 64
DEFAULT_TIMEOUT = 60.0


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )


def _open(url: str, timeout: float = DEFAULT_TIMEOUT):
    req = Request(url, headers={"User-Agent": USER_AGENT})
    return urlopen(req, timeout=timeout)


def _download(url: str, out_path: Path, timeout: float = DEFAULT_TIMEOUT) -> int:
    """Скачать файл в out_path (атомарно через .part + rename). Возвращает байты."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".part")
    if tmp.exists():
        tmp.unlink()
    total = 0
    try:
        with _open(url, timeout=timeout) as resp, open(tmp, "wb") as f:
            while True:
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                f.write(chunk)
                total += len(chunk)
        if total == 0:
            tmp.unlink(missing_ok=True)
            raise RuntimeError("empty response")
        tmp.replace(out_path)
        return total
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _probe(path: Path) -> dict:
    """Открыть видео через cv2 и вернуть метаданные. Если cv2 нет — заглушка."""
    try:
        import cv2  # type: ignore
    except ImportError:
        return {"ok": True, "skipped": "cv2 not installed"}
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        cap.release()
        return {"ok": False, "error": "cv2 failed to open"}
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        ok, frame = cap.read()
        duration = frames / fps if fps > 0 else 0.0
        return {
            "ok": ok and frame is not None,
            "fps": round(fps, 2),
            "frames": frames,
            "width": width,
            "height": height,
            "duration_sec": round(duration, 2),
        }
    finally:
        cap.release()


def _load_rows(csv_path: Path) -> list[dict]:
    with open(csv_path, encoding="utf-8") as f:
        rd = csv.DictReader(f, delimiter=";")
        return list(rd)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Скачать demo-видео по sources.csv (Pexels).")
    p.add_argument("--csv", default="data/demo_videos/sources.csv")
    p.add_argument("--out", default="data/demo_videos/raw")
    p.add_argument("--only", default="", help="Через запятую — какие id скачивать (пусто = все).")
    p.add_argument("--skip-existing", action="store_true", help="Не перекачивать, если файл уже есть.")
    p.add_argument("--probe", action="store_true", help="После скачивания — открыть через cv2 и проверить.")
    p.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    p.add_argument("--verbose", "-v", action="store_true")
    args = p.parse_args(argv)

    _setup_logging(args.verbose)
    socket.setdefaulttimeout(args.timeout)

    csv_path = Path(args.csv).resolve()
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    if not csv_path.exists():
        logger.error("sources.csv не найден: %s", csv_path)
        return 2

    rows = _load_rows(csv_path)
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    if only:
        rows = [r for r in rows if r.get("id") in only]
    logger.info("К скачиванию: %d из %d", len(rows), len(_load_rows(csv_path)))

    ok_n, skip_n, fail_n = 0, 0, 0
    for row in rows:
        rid = row.get("id", "?")
        filename = row.get("filename", "")
        if not filename:
            logger.warning("[%s] нет filename — пропуск", rid)
            fail_n += 1
            continue
        target = out_dir / filename
        if target.exists() and args.skip_existing:
            logger.info("[%s] %s уже есть — skip", rid, filename)
            skip_n += 1
            continue

        # Список URL-ов попробовать по порядку: direct → /download/video/.
        urls = []
        if row.get("direct_mp4_url"):
            urls.append(row["direct_mp4_url"])
        if row.get("source_url") and "/video/" in row["source_url"]:
            # /video/foo-NNN/ → /download/video/NNN/
            with contextlib.suppress(Exception):
                tail = row["source_url"].rstrip("/").rsplit("-", 1)[-1]
                fallback = f"https://www.pexels.com/download/video/{tail}/"
                if fallback not in urls:
                    urls.append(fallback)
        downloaded = False
        last_err = ""
        for url in urls:
            try:
                logger.info("[%s] → %s", rid, url)
                size = _download(url, target, timeout=args.timeout)
                logger.info("[%s] OK %.1f MB", rid, size / 1024 / 1024)
                downloaded = True
                break
            except HTTPError as exc:
                last_err = f"HTTP {exc.code}"
            except URLError as exc:
                last_err = f"URL {exc.reason}"
            except Exception as exc:
                last_err = str(exc)
            logger.warning("[%s] не удалось: %s", rid, last_err)
        if not downloaded:
            logger.error("[%s] FAIL — ни один URL не сработал (%s)", rid, last_err)
            fail_n += 1
            continue

        ok_n += 1

        if args.probe:
            meta = _probe(target)
            if meta.get("ok"):
                logger.info(
                    "[%s] probe ok: %dx%d %.1fFPS %d frames %.1fs",
                    rid, meta.get("width", 0), meta.get("height", 0),
                    meta.get("fps", 0.0), meta.get("frames", 0),
                    meta.get("duration_sec", 0.0),
                )
            else:
                logger.warning("[%s] probe FAIL: %s", rid, meta.get("error"))

    logger.info("Итого: ok=%d skip=%d fail=%d, каталог=%s", ok_n, skip_n, fail_n, out_dir)
    if fail_n:
        logger.info(
            "Не все скачались. Возможные причины: rate-limit Pexels CDN, "
            "блокировка корпоративного фаервола, либо URL изменился.\n"
            "  Решение: открыть страницу из source_url и скачать вручную, "
            "положить в %s с правильным именем.",
            out_dir,
        )
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
