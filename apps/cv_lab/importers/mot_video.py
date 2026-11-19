"""Импорт «видео + разметка MOT» в набор лаборатории CV.

Из одного ролика с разметкой треков (MOT 1.1, как в экспорте CVAT) строится:
  * кадры набора (каждый every_n-й) с рамками разметки и тегами условий
    съёмки — для оценки обнаружения и подсчёта по кадрам;
  * загруженное видео с линией подсчёта и эталоном прохода (LabCountingGT,
    source=reference), выведенным из треков для этой линии, — для оценки
    подсчёта на проходе.

Нумерация: кадры MOT начинаются с 1, индексы кадров видео — с 0.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

from django.core.files import File
from django.core.files.base import ContentFile
from django.db import transaction

from ..models import LabAnnotation, LabCountingGT, LabDataset, LabDatasetItem
from ..services.passage import evaluate_passage_levels, parse_mot
from ._common import normalize_bbox


def read_mot_text(path: str | Path) -> str:
    """Текст gt.txt из файла или из ZIP-экспорта CVAT (gt/gt.txt)."""
    p = Path(path)
    if p.suffix.lower() == ".zip":
        with zipfile.ZipFile(p) as zf:
            name = next((n for n in zf.namelist() if n.replace("\\", "/").endswith("gt/gt.txt")), None)
            if name is None:
                raise ValueError(f"В архиве {p.name} нет gt/gt.txt")
            return zf.read(name).decode("utf-8")
    return p.read_text(encoding="utf-8")


def _jpeg(rgb, quality: int) -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(rgb).save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def import_mot_video(
    *,
    dataset: LabDataset,
    video_path: str | Path,
    mot_text: str,
    every_n: int = 1,
    max_frames: int | None = None,
    line: list[list[float]] | None = None,
    direction_mode: str = "into_pen",
    tags: list[str] | tuple[str, ...] = (),
    dense_threshold: int | None = None,
    class_name: str = "sheep",
    jpeg_quality: int = 90,
) -> dict[str, Any]:
    """Импортировать ролик с разметкой MOT в набор. Возвращает сводку импорта."""
    from apps.cv.models import UploadedVideo
    from apps.cv.video_processing import iter_video_frames, probe_video

    video_path = Path(video_path)
    frames = parse_mot(mot_text)
    meta = probe_video(str(video_path))
    zone = {"line": [[float(v) for v in pt] for pt in line]} if line else {}

    with transaction.atomic():
        uv = UploadedVideo(
            tenant=dataset.lab_session.tenant, original_name=video_path.name[:255],
            size_bytes=video_path.stat().st_size, fps=meta.fps or None, width=meta.width or None,
            height=meta.height or None, duration_sec=meta.duration_sec or None, zone_config=zone,
        )
        with video_path.open("rb") as f:
            uv.file.save(video_path.name, File(f), save=False)
        uv.save()

        n_items = n_boxes = 0
        for frame_index, rgb in iter_video_frames(str(video_path), frame_skip=max(1, every_n), max_frames=max_frames):
            objects = frames.get(frame_index + 1, [])
            item_tags = list(tags)
            if dense_threshold is not None:
                item_tags.append("dense" if len(objects) >= dense_threshold else "sparse")
            h, w = rgb.shape[:2]  # type: ignore[attr-defined]  # iter_video_frames отдаёт ndarray
            item = LabDatasetItem(dataset=dataset, frame_index=frame_index, source_video=uv, width=w, height=h,
                                  timestamp_sec=(frame_index / meta.fps) if meta.fps else None, tags=item_tags)
            item.image.save(f"{video_path.stem}_frame_{frame_index:06d}.jpg",
                            ContentFile(_jpeg(rgb, jpeg_quality)), save=False)
            item.save()
            LabAnnotation.objects.bulk_create([
                LabAnnotation(item=item, class_id=0, class_name=class_name,
                              bbox_json=normalize_bbox(o["bbox"][0], o["bbox"][1], o["bbox"][2], o["bbox"][3], w, h),
                              source=LabAnnotation.Source.IMPORT)
                for o in objects
            ])
            n_items += 1
            n_boxes += len(objects)

        passage = None
        if zone:
            passage = evaluate_passage_levels(frames, zone, direction_mode)
            ref = passage["reference"]
            LabCountingGT.objects.create(
                dataset=dataset, source_video=uv, source=LabCountingGT.Source.REFERENCE,
                gt_count_in=ref["count_in"], gt_count_out=ref["count_out"],
                gt_total=ref["count_in"] + ref["count_out"],
                notes=json.dumps({"derived_from": "MOT tracks", "zone_config": zone, "direction_mode": direction_mode,
                                  "n_tracks": ref["n_tracks"]}, ensure_ascii=False),
            )

        if not dataset.classes_json:
            dataset.classes_json = [{"id": 0, "name": class_name}]
            dataset.save(update_fields=["classes_json", "updated_at"])
        dataset.recount()

    return {
        "video": str(uv.id),
        "items": n_items,
        "boxes": n_boxes,
        "mot_frames": len(frames),
        "zone_config": zone or None,
        "passage": passage,
    }
