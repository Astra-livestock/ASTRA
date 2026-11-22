#!/usr/bin/env python
"""
experiment_passage.py — абляции подсчёта на проходе: шаг кадров, трекер, признак недосчёта.

Детектор (ONNX на CPU, как в поставке) запускается по одному разу на кадр;
рамки с уверенностью от 0,05 сохраняются в JSON. Все абляции считаются по
этому кэшу, поэтому сравнение идёт на одних и тех же детекциях.

Шаги (подробно — docs/CV.md, раздел 4.6):
  1. detect-video  — рамки модели по всем кадрам ролика ICAERUS;
     detect-items  — рамки модели по кадрам набора лаборатории (AUTH-Sheep);
  2. passage       — проход через линию при шаге кадров 1/2/3 и трёх трекерах:
                     жадный IoU-трекер АСТРА (как в поставке и с допуском
                     пропусков, умноженным на шаг) и ByteTrack (supervision, MIT);
  3. undercount    — связь числа подпороговых рамок (0,05–0,25) с недосчётом
                     по кадру: корреляция Спирмена и ROC AUC для «недосчёт > 2».

ByteTrack нужен только этому сценарию и в поставку не входит:
    pip install --no-deps --target <каталог> supervision==0.25.1
    PYTHONPATH=<каталог> python scripts/experiment_passage.py passage …
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE_SCORE = 0.05     # нижняя граница кэша рамок
COUNT_SCORE = 0.25     # рабочий порог подсчёта АСТРА
UNDERCOUNT_MARGIN = 2  # «недосчёт» кадра: эталон − найдено > 2
# astra_iou — как в поставке; astra_iou_scaled — допуск пропусков трека умножен на шаг кадров.
TRACKERS = ("astra_iou", "astra_iou_scaled", "bytetrack")


def _django():
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")
    import django

    django.setup()


def _detector(model: str):
    """model — «имя:версия» ModelVersion; порог детектора снижается до CACHE_SCORE."""
    from apps.cv.models import ModelVersion
    from apps.cv_lab.services.runner import _load_detector

    name, _, version = model.partition(":")
    mv = ModelVersion.objects.get(name=name, version=version)
    config = dict(mv.config_json or {})
    config["score_threshold"] = config["conf_threshold"] = CACHE_SCORE
    return mv, _load_detector(mv, config)


def _model_meta(mv) -> dict:
    from scripts.experiment_icaerus import sha256

    meta = {"name": mv.name, "version": mv.version, "id": str(mv.id), "weights_path": mv.weights_path}
    if mv.weights_path and Path(mv.weights_path).is_file():
        meta["weights_sha256"] = sha256(Path(mv.weights_path))
    return meta


def _boxes(dets) -> list[list[float]]:
    return [[*map(int, d.bbox), round(float(d.score), 5)] for d in dets if d.score >= CACHE_SCORE]


# ---------------------------------------------------------------------------
# 1. Кэш детекций
# ---------------------------------------------------------------------------
def detect_video(model: str, video: Path, out: Path) -> dict:
    _django()
    from apps.cv.video_processing import iter_video_frames, probe_video
    from scripts.experiment_icaerus import sha256

    mv, det = _detector(model)
    frames = {}
    for idx, rgb in iter_video_frames(str(video), frame_skip=1):
        frames[idx] = _boxes(det.detect(rgb))
    meta = probe_video(str(video))
    result = {"model": _model_meta(mv), "video": str(video), "video_sha256": sha256(video),
              "fps": meta.fps, "cache_score": CACHE_SCORE, "frames": frames}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result), encoding="utf-8")
    return {"frames": len(frames), "out": str(out)}


def detect_items(model: str, dataset: str, out: Path, target_class: str = "sheep") -> dict:
    """Рамки модели и эталонное число объектов по каждому кадру набора лаборатории."""
    _django()
    import numpy as np
    from PIL import Image

    from apps.cv_lab.models import LabAnnotation, LabDataset, LabDatasetItem

    mv, det = _detector(model)
    ds = LabDataset.objects.get(name=dataset)
    items = []
    for item in LabDatasetItem.objects.filter(dataset=ds).exclude(image="").order_by("frame_index", "id"):
        with item.image.open("rb") as f:
            rgb = np.asarray(Image.open(f).convert("RGB"))
        anns = LabAnnotation.objects.filter(item=item)
        n_gt = sum(1 for a in anns if (a.class_name or target_class).lower() == target_class)
        items.append({"id": str(item.id), "frame_index": item.frame_index, "tags": item.tags or [],
                      "n_gt": n_gt, "boxes": _boxes(det.detect(rgb))})
    result = {"model": _model_meta(mv), "dataset": dataset, "dataset_id": str(ds.id),
              "cache_score": CACHE_SCORE, "items": items}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result), encoding="utf-8")
    return {"items": len(items), "out": str(out)}


# ---------------------------------------------------------------------------
# 2. Проход: шаг кадров × трекер
# ---------------------------------------------------------------------------
class _Track:
    """Минимальный трек для ZoneEvaluator: id, рамка, история центров."""

    def __init__(self, track_id: str):
        self.track_id = track_id
        self.bbox = (0, 0, 0, 0)
        self.centroid_history: list[tuple[float, float]] = []


def _count_bytetrack(frames: dict[int, list], step: int, fps: float, zone: dict, direction: str) -> dict:
    import numpy as np
    import supervision as sv

    from apps.cv.pipelines.counting import ZoneEvaluator, _centroid

    tracker = sv.ByteTrack(track_activation_threshold=COUNT_SCORE, frame_rate=max(1, round(fps / step)))
    evaluator = ZoneEvaluator(zone, direction_mode=direction)
    tracks: dict[int, _Track] = {}
    counts = {"in": 0, "out": 0}
    for idx in sorted(frames):
        if idx % step:
            continue
        boxes = frames[idx]
        xyxy = np.array([b[:4] for b in boxes], dtype=float).reshape(-1, 4)
        conf = np.array([b[4] for b in boxes], dtype=float)
        tracked = tracker.update_with_detections(sv.Detections(xyxy=xyxy, confidence=conf,
                                                               class_id=np.zeros(len(boxes), dtype=int)))
        for bbox, tid in zip(tracked.xyxy, tracked.tracker_id, strict=True):
            t = tracks.setdefault(int(tid), _Track(f"bt-{int(tid)}"))
            t.bbox = tuple(int(v) for v in bbox)
            t.centroid_history = (t.centroid_history + [_centroid(t.bbox)])[-30:]
            direction_hit = evaluator.step(t, idx)
            if direction_hit in counts:
                counts[direction_hit] += 1
    return {"count_in": counts["in"], "count_out": counts["out"]}


def _count_astra(frames: dict[int, list], step: int, zone: dict, direction: str, *,
                 scale_missing: bool = False) -> dict:
    """Трекер АСТРА. max_missing_frames задан в кадрах исходного ролика (5), поэтому
    при шаге 3 трек теряется уже после двух пропусков подряд; scale_missing=True
    умножает допуск на шаг — те же 5 пропущенных обработанных кадров при любом шаге."""
    from apps.cv.pipelines.counting import CountingPipeline, Detection

    pipeline = CountingPipeline(detector=None, zone_config=zone, direction_mode=direction, min_score=COUNT_SCORE)
    if scale_missing:
        pipeline.tracker.max_missing_frames *= step
    for idx in sorted(frames):
        if idx % step:
            continue
        dets = [Detection(bbox=tuple(b[:4]), score=b[4], class_id=0, class_name="sheep") for b in frames[idx]]
        pipeline.step(None, idx, detections=dets)
    return {"count_in": pipeline.raw_count_in, "count_out": pipeline.raw_count_out}


def passage(dets: Path, mot: Path, line: str, out: Path, steps=(1, 2, 3), direction: str = "into_pen") -> dict:
    _django()
    from apps.cv_lab.services.passage import parse_mot, passage_error, reference_crossings

    cache = json.loads(dets.read_text(encoding="utf-8"))
    frames = {int(k): v for k, v in cache["frames"].items()}
    x1, y1, x2, y2 = (float(v) for v in line.split(","))
    zone = {"line": [[x1, y1], [x2, y2]]}
    ref = reference_crossings(parse_mot(mot.read_text(encoding="utf-8")), zone, direction)
    rows = []
    for step in steps:
        for name in TRACKERS:
            if name == "bytetrack":
                pred = _count_bytetrack(frames, step, cache["fps"], zone, direction)
            else:
                pred = _count_astra(frames, step, zone, direction, scale_missing=name == "astra_iou_scaled")
            rows.append({"frame_skip": step, "effective_fps": round(cache["fps"] / step, 3), "tracker": name,
                         **passage_error(pred, ref)})
    result = {"model": cache["model"], "video": cache["video"], "video_sha256": cache["video_sha256"],
              "zone": zone, "reference": ref, "count_score": COUNT_SCORE, "rows": rows}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


# ---------------------------------------------------------------------------
# 3. Признак недосчёта
# ---------------------------------------------------------------------------
def _frame_rows_video(cache: dict, mot: Path) -> list[dict]:
    from apps.cv_lab.services.passage import parse_mot

    gt = parse_mot(mot.read_text(encoding="utf-8"))
    rows = []
    for k, boxes in cache["frames"].items():
        idx = int(k)
        rows.append({"frame": idx, "n_gt": len(gt.get(idx + 1, [])), "boxes": boxes})  # MOT считает кадры с 1
    return rows


def _auc(scores: list[float], labels: list[bool]) -> float | None:
    """ROC AUC через ранги (Манн — Уитни), ничьи — половина."""
    pos = [s for s, y in zip(scores, labels, strict=True) if y]
    neg = [s for s, y in zip(scores, labels, strict=True) if not y]
    if not pos or not neg:
        return None
    wins = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def undercount(inputs: list[tuple[str, Path, Path | None]], out: Path) -> dict:
    """inputs — (метка, кэш детекций, gt.txt или None для набора detect-items)."""
    _django()
    from scipy.stats import spearmanr

    groups = []
    for label, path, mot in inputs:
        cache = json.loads(path.read_text(encoding="utf-8"))
        rows = _frame_rows_video(cache, mot) if mot else [
            {"frame": it["frame_index"], "n_gt": it["n_gt"], "boxes": it["boxes"],
             "other_species": "other_species" in it["tags"]} for it in cache["items"]]
        frames = []
        for r in rows:
            scores = [b[4] for b in r["boxes"]]
            n_pred = sum(s >= COUNT_SCORE for s in scores)
            n_low = sum(CACHE_SCORE <= s < COUNT_SCORE for s in scores)
            frames.append({"frame": r["frame"], "n_gt": r["n_gt"], "n_pred": n_pred, "n_low": n_low,
                           "low_share": n_low / (n_low + n_pred) if (n_low + n_pred) else 0.0,
                           "deficit": r["n_gt"] - n_pred})
        deficits = [f["deficit"] for f in frames]
        flags = [f["deficit"] > UNDERCOUNT_MARGIN for f in frames]
        rho_low = spearmanr([f["n_low"] for f in frames], deficits)
        rho_share = spearmanr([f["low_share"] for f in frames], deficits)
        groups.append({
            "label": label, "model": cache["model"], "frames": len(frames),
            "gt_total": sum(f["n_gt"] for f in frames), "pred_total": sum(f["n_pred"] for f in frames),
            "low_total": sum(f["n_low"] for f in frames),
            "undercount_frames": sum(flags),
            "spearman_n_low": {"rho": _nan_none(rho_low.statistic), "p": _nan_none(rho_low.pvalue)},
            "spearman_low_share": {"rho": _nan_none(rho_share.statistic), "p": _nan_none(rho_share.pvalue)},
            "auc_n_low": _auc([f["n_low"] for f in frames], flags),
            "auc_low_share": _auc([f["low_share"] for f in frames], flags),
            "per_frame": frames,
        })
    result = {"cache_score": CACHE_SCORE, "count_score": COUNT_SCORE, "undercount_margin": UNDERCOUNT_MARGIN,
              "groups": groups}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return {g["label"]: {k: g[k] for k in g if k != "per_frame"} for g in groups}


def _nan_none(v):
    v = float(v)
    return None if v != v else round(v, 4)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    sub = p.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("detect-video")
    v.add_argument("--model", required=True, help="ModelVersion «имя:версия»")
    v.add_argument("--video", type=Path, required=True)
    v.add_argument("--out", type=Path, required=True)
    i = sub.add_parser("detect-items")
    i.add_argument("--model", required=True)
    i.add_argument("--dataset", required=True, help="Название LabDataset")
    i.add_argument("--out", type=Path, required=True)
    s = sub.add_parser("passage")
    s.add_argument("--dets", type=Path, required=True)
    s.add_argument("--mot", type=Path, required=True)
    s.add_argument("--line", default="0,540,1440,540")
    s.add_argument("--out", type=Path, required=True)
    u = sub.add_parser("undercount")
    u.add_argument("--input", action="append", required=True,
                   help="метка=кэш.json[=gt.txt]; без gt.txt — кэш detect-items")
    u.add_argument("--out", type=Path, required=True)
    a = p.parse_args(argv)

    if a.cmd == "detect-video":
        result = detect_video(a.model, a.video, a.out)
    elif a.cmd == "detect-items":
        result = detect_items(a.model, a.dataset, a.out)
    elif a.cmd == "passage":
        result = passage(a.dets, a.mot, a.line, a.out)
        result = {"reference": result["reference"], "rows": result["rows"]}
    else:
        inputs = []
        for spec in a.input:
            parts = spec.split("=")
            inputs.append((parts[0], Path(parts[1]), Path(parts[2]) if len(parts) > 2 else None))
        result = undercount(inputs, a.out)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    sys.exit(main())
