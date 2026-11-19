"""Подсчёт на проходе: эталон из треков разметки и оценка пайплайна АСТРА по видео.

Эталон прохода выводится из разметки в формате MOT (у каждой рамки есть ID
трека). Для заданной линии возможны три уровня сравнения:

1. reference      — эталон: животное прошло, если центр его рамки в первом и
                    в последнем кадре трека лежит по разные стороны линии.
                    Направление задаётся стороной, на которой трек кончился.
2. zone_rule      — правило зоны АСТРА (ZoneEvaluator с min_track_length и
                    cooldown) на эталонных треках: ошибка самого правила при
                    идеальном обнаружении и сопровождении.
3. tracker_on_gt  — полный пайплайн АСТРА (IoU-трекер + зона) на эталонных
                    рамках без ID: ошибка трекера без ошибок детектора.

Четвёртый уровень — пайплайн с реальной моделью по кадрам видео
(evaluate_video_counting): сквозная ошибка подсчёта.
"""
from __future__ import annotations

import time
from collections import defaultdict
from typing import Any

from apps.cv.pipelines.counting import (
    CountingPipeline,
    Detection,
    TrackState,
    ZoneEvaluator,
    _centroid,
    _side_of_line,
)


# ---------------------------------------------------------------------------
# Разметка MOT
# ---------------------------------------------------------------------------
def parse_mot(text: str, *, keep_classes: set[int] | None = None) -> dict[int, list[dict]]:
    """MOT 1.1: frame, track_id, x, y, w, h, not_ignored, class_id, visibility.

    Возвращает {frame (с 1): [{track_id, bbox (x1,y1,x2,y2), class_id}, ...]}.
    Строки с not_ignored = 0 пропускаются.
    """
    frames: dict[int, list[dict]] = defaultdict(list)
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 6:
            raise ValueError(f"MOT: в строке меньше 6 полей: {line!r}")
        frame, tid = int(float(parts[0])), int(float(parts[1]))
        x, y, w, h = (float(v) for v in parts[2:6])
        not_ignored = int(float(parts[6])) if len(parts) > 6 else 1
        class_id = int(float(parts[7])) if len(parts) > 7 else 1
        if not not_ignored:
            continue
        if keep_classes is not None and class_id not in keep_classes:
            continue
        frames[frame].append({
            "track_id": tid,
            "bbox": (int(round(x)), int(round(y)), int(round(x + w)), int(round(y + h))),
            "class_id": class_id,
        })
    return dict(frames)


def _line(zone_config: dict) -> tuple[tuple[float, float], tuple[float, float]]:
    line = (zone_config or {}).get("line")
    if not line or len(line) != 2:
        raise ValueError("Для эталона прохода нужна линия zone_config = {'line': [[x1, y1], [x2, y2]]}.")
    return (float(line[0][0]), float(line[0][1])), (float(line[1][0]), float(line[1][1]))


def _direction(side: int, direction_mode: str) -> str:
    # Та же договорённость, что в ZoneEvaluator: положительная сторона = «in» для into_pen.
    positive_is_in = direction_mode != "out_of_pen"
    return "in" if (side > 0) == positive_is_in else "out"


def reference_crossings(frames: dict[int, list[dict]], zone_config: dict,
                        direction_mode: str = "into_pen") -> dict[str, Any]:
    """Эталон: сколько треков начались по одну сторону линии и кончились по другую."""
    line = _line(zone_config)
    first: dict[int, int] = {}
    last: dict[int, int] = {}
    for frame in sorted(frames):
        for obj in frames[frame]:
            side = _side_of_line(_centroid(obj["bbox"]), line)
            if side == 0:
                continue
            first.setdefault(obj["track_id"], side)
            last[obj["track_id"]] = side
    count_in = count_out = 0
    crossed = []
    for tid, start in first.items():
        end = last[tid]
        if start != end:
            direction = _direction(end, direction_mode)
            crossed.append({"track_id": tid, "direction": direction})
            if direction == "in":
                count_in += 1
            else:
                count_out += 1
    return {"count_in": count_in, "count_out": count_out, "n_tracks": len(first),
            "crossed": sorted(crossed, key=lambda c: c["track_id"])}


def zone_rule_counts(frames: dict[int, list[dict]], zone_config: dict, direction_mode: str = "into_pen",
                     *, min_track_length: int | None = None, cooldown_frames: int | None = None) -> dict[str, int]:
    """Правило зоны АСТРА на эталонных треках (ID из разметки, без трекера)."""
    zone = ZoneEvaluator(zone_config, direction_mode=direction_mode,
                         min_track_length=min_track_length, cooldown_frames=cooldown_frames)
    tracks: dict[int, TrackState] = {}
    count_in = count_out = 0
    for frame in sorted(frames):
        for obj in frames[frame]:
            trk = tracks.get(obj["track_id"])
            if trk is None:
                trk = tracks[obj["track_id"]] = TrackState(
                    track_id=str(obj["track_id"]), bbox=obj["bbox"], score=1.0, last_seen_frame=frame)
            trk.bbox = obj["bbox"]
            trk.last_seen_frame = frame
            trk.centroid_history.append(_centroid(obj["bbox"]))
            direction = zone.step(trk, frame)
            if direction == "in":
                count_in += 1
            elif direction == "out":
                count_out += 1
    return {"count_in": count_in, "count_out": count_out}


def tracker_on_gt_counts(frames: dict[int, list[dict]], zone_config: dict, direction_mode: str = "into_pen",
                         *, min_track_length: int | None = None, cooldown_frames: int | None = None) -> dict[str, int]:
    """Пайплайн АСТРА (IoU-трекер + зона) на эталонных рамках без ID треков."""
    pipeline = CountingPipeline(detector=None, zone_config=zone_config, direction_mode=direction_mode,
                                min_score=0.0, min_track_length=min_track_length, cooldown_frames=cooldown_frames)
    if not frames:
        return {"count_in": 0, "count_out": 0}
    for frame in range(min(frames), max(frames) + 1):
        dets = [Detection(bbox=o["bbox"], score=1.0, class_id=0, class_name="sheep") for o in frames.get(frame, [])]
        pipeline.step(None, frame, detections=dets)
    return {"count_in": pipeline.raw_count_in, "count_out": pipeline.raw_count_out}


def passage_error(pred: dict, ref: dict) -> dict[str, Any]:
    """Ошибка подсчёта прохода против эталона."""
    err_in = int(pred["count_in"]) - int(ref["count_in"])
    err_out = int(pred["count_out"]) - int(ref["count_out"])
    ref_total = int(ref["count_in"]) + int(ref["count_out"])
    pred_total = int(pred["count_in"]) + int(pred["count_out"])
    return {
        "count_in": int(pred["count_in"]),
        "count_out": int(pred["count_out"]),
        "error_in": err_in,
        "error_out": err_out,
        "abs_error_total": abs(pred_total - ref_total),
        "ape_total": (abs(pred_total - ref_total) / ref_total * 100.0) if ref_total else None,
    }


def evaluate_passage_levels(frames: dict[int, list[dict]], zone_config: dict, direction_mode: str = "into_pen",
                            **zone_kwargs) -> dict[str, Any]:
    """Эталон + ошибка правила зоны и трекера на одном ролике."""
    ref = reference_crossings(frames, zone_config, direction_mode)
    return {
        "reference": ref,
        "zone_rule": passage_error(zone_rule_counts(frames, zone_config, direction_mode, **zone_kwargs), ref),
        "tracker_on_gt": passage_error(tracker_on_gt_counts(frames, zone_config, direction_mode, **zone_kwargs), ref),
    }


# ---------------------------------------------------------------------------
# Сквозной подсчёт моделью по видео
# ---------------------------------------------------------------------------
def evaluate_video_counting(video_path: str, detector, zone_config: dict, *, direction_mode: str = "into_pen",
                            keep_classes=None, min_score: float | None = None, frame_skip: int = 1,
                            max_frames: int | None = None, min_track_length: int | None = None,
                            cooldown_frames: int | None = None) -> dict[str, Any]:
    """Прогнать пайплайн АСТРА с детектором по видео, не создавая рабочих сессий."""
    from apps.cv.video_processing import iter_video_frames

    pipeline = CountingPipeline(detector=detector, zone_config=zone_config, direction_mode=direction_mode,
                                min_score=min_score, keep_classes=keep_classes,
                                min_track_length=min_track_length, cooldown_frames=cooldown_frames)
    n_frames = 0
    latency_ms: list[float] = []
    for frame_index, rgb in iter_video_frames(video_path, frame_skip=frame_skip, max_frames=max_frames):
        t0 = time.perf_counter()
        dets = detector.detect(rgb)
        latency_ms.append((time.perf_counter() - t0) * 1000.0)
        pipeline.step(rgb, frame_index, detections=dets)
        n_frames += 1
    return {
        "count_in": pipeline.raw_count_in,
        "count_out": pipeline.raw_count_out,
        "n_frames": n_frames,
        "frame_skip": frame_skip,
        "mean_latency_ms": (sum(latency_ms) / len(latency_ms)) if latency_ms else None,
        "params": pipeline.params_snapshot(),
    }
