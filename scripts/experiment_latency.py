#!/usr/bin/env python
"""
experiment_latency.py — задержка детектора на CPU, отдельно от оценки качества.

Задержки в ZIP cv_evaluate снимаются попутно и зависят от того, что ещё
работает на машине. Этот замер выполняется отдельно, на простаивающей
машине: одна модель за раз, те же кадры, разогрев, затем N замеров полного
вызова детектора АСТРА (подготовка кадра, ONNX Runtime, разбор выхода, NMS).

    python scripts/experiment_latency.py --model "yolo11n ICAERUS:u84-fold13" \\
        --model … --video data/external/…/crop_23.11.23-13.MP4 --out latency.json

Результат: на модель p50/p95/среднее, мс, и кадров в секунду при шаге 1;
плюс процессор, число потоков ONNX Runtime и версии библиотек.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _django():
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")
    import django

    django.setup()


def _cpu_name() -> str:
    if sys.platform == "win32":
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
    for line in Path("/proc/cpuinfo").read_text().splitlines():
        if line.startswith("model name"):
            return line.split(":", 1)[1].strip()
    return platform.processor()


def _frames(video: Path, n: int) -> list:
    from apps.cv.video_processing import iter_video_frames

    frames = []
    for _, rgb in iter_video_frames(str(video), frame_skip=1):
        frames.append(rgb)
        if len(frames) >= n:
            break
    return frames


def measure(model: str, frames: list, warmup: int) -> dict:
    from apps.cv.models import ModelVersion
    from apps.cv_lab.services.runner import _load_detector

    name, _, version = model.partition(":")
    mv = ModelVersion.objects.get(name=name, version=version)
    det = _load_detector(mv, dict(mv.config_json or {}))
    for rgb in frames[:warmup]:
        det.detect(rgb)
    times = []
    for rgb in frames:
        t0 = time.perf_counter()
        det.detect(rgb)
        times.append((time.perf_counter() - t0) * 1000.0)
    times.sort()
    p50 = statistics.median(times)
    return {"model": model, "n": len(times), "p50_ms": p50, "p95_ms": times[int(round(0.95 * (len(times) - 1)))],
            "mean_ms": statistics.mean(times), "fps_at_p50": 1000.0 / p50,
            "input_size": (mv.config_json or {}).get("input_size"),
            "output_format": (mv.config_json or {}).get("output_format", "yolo")}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    p.add_argument("--model", action="append", required=True, help="ModelVersion «имя:версия»; можно несколько")
    p.add_argument("--video", type=Path, required=True)
    p.add_argument("--frames", type=int, default=100)
    p.add_argument("--warmup", type=int, default=10)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args(argv)
    _django()
    import onnxruntime as ort

    frames = _frames(a.video, a.frames)
    rows = []
    for m in a.model:
        rows.append(measure(m, frames, a.warmup))
        print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
    result = {
        "cpu": _cpu_name(), "logical_cpus": os.cpu_count(), "platform": platform.platform(),
        "python": platform.python_version(), "onnxruntime": ort.__version__,
        "ort_threads": "по умолчанию ONNX Runtime (intra-op = число физических ядер)",
        "video": str(a.video), "frames": len(frames), "warmup": a.warmup, "rows": rows,
    }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
