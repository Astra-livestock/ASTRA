"""Импорт «видео + покадровая разметка COCO» в набор лаборатории CV.

Для наборов, где каждому кадру видео соответствует изображение COCO с именем
`<видео>_<номер кадра с 1>` (так экспортирует CVAT, например AUTH-Sheep).
Из ролика берётся равномерная случайная выборка кадров с фиксированным
seed; кадры можно уменьшить (рамки масштабируются вместе с ними). В набор
попадают рамки только целевых классов; кадры, где размечены животные других
видов, получают тег `other_species` — по нему видно, путает ли модель их с
целевым видом.

Видео в хранилище не копируется: для оценки по кадрам оно не нужно.
"""
from __future__ import annotations

import random
from typing import Any

from django.core.files.base import ContentFile
from django.db import transaction

from ..models import LabAnnotation, LabDataset, LabDatasetItem
from ._common import normalize_bbox
from .mot_video import _jpeg

#: Классы, которые не считаются «другими животными» (люди, техника и т. п.).
NON_ANIMAL = frozenset({"human", "person", "car", "vehicle"})


def coco_frames(coco: dict, classes: set[str]) -> tuple[dict[int, list[tuple]], dict[int, set[str]], int]:
    """Разметка COCO → {кадр (с 1): [(x1, y1, x2, y2), …]} целевых классов.

    Второй результат — {кадр: имена прочих размеченных классов}, третий —
    число изображений COCO (= кадров видео).
    """
    names = {c["id"]: c["name"] for c in coco.get("categories", [])}
    frame_of: dict[int, int] = {}
    for img in coco.get("images", []):
        stem = str(img["file_name"]).rsplit(".", 1)[0]
        tail = stem.rsplit("_", 1)[-1]
        if not tail.isdigit():
            raise ValueError(f"COCO: имя изображения без номера кадра: {img['file_name']!r}")
        frame_of[img["id"]] = int(tail)
    boxes: dict[int, list[tuple]] = {}
    others: dict[int, set[str]] = {}
    for ann in coco.get("annotations", []):
        frame = frame_of.get(ann["image_id"])
        if frame is None:
            continue
        name = names.get(ann["category_id"], "")
        if name in classes:
            x, y, w, h = (float(v) for v in ann["bbox"])
            boxes.setdefault(frame, []).append((x, y, x + w, y + h))
        else:
            others.setdefault(frame, set()).add(name)
    return boxes, others, len(frame_of)


def sample_frames(n_frames: int, sample: int | None, seed: int) -> list[int]:
    """Номера кадров (с 1): все или `sample` штук равномерно-случайно, по возрастанию."""
    frames = list(range(1, n_frames + 1))
    if sample is None or sample >= n_frames:
        return frames
    return sorted(random.Random(seed).sample(frames, sample))


def import_coco_video(
    *,
    dataset: LabDataset,
    video_path: str,
    coco: dict,
    classes: tuple[str, ...] = ("sheep",),
    sample: int | None = None,
    seed: int = 0,
    max_side: int | None = None,
    tags: list[str] | tuple[str, ...] = (),
    jpeg_quality: int = 90,
) -> dict[str, Any]:
    """Импортировать выборку кадров ролика с разметкой COCO. Возвращает сводку."""
    import cv2

    from apps.cv.video_processing import iter_video_frames

    target = set(classes)
    boxes, others, n_frames = coco_frames(coco, target)
    chosen = sample_frames(n_frames, sample, seed)
    wanted = set(chosen)
    stem = str(video_path).replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
    n_items = n_boxes = n_other = 0

    with transaction.atomic():
        for frame_index, rgb in iter_video_frames(str(video_path), max_frames=max(chosen) if chosen else 0):
            frame = frame_index + 1
            if frame not in wanted:
                continue
            h0, w0 = rgb.shape[:2]  # type: ignore[attr-defined]  # iter_video_frames отдаёт ndarray
            scale = 1.0
            if max_side and max(h0, w0) > max_side:
                scale = max_side / max(h0, w0)
                rgb = cv2.resize(rgb, (round(w0 * scale), round(h0 * scale)),  # type: ignore[call-overload]
                                 interpolation=cv2.INTER_AREA)
            h, w = rgb.shape[:2]  # type: ignore[attr-defined]
            other = sorted(n for n in others.get(frame, set()) if n not in NON_ANIMAL)
            item_tags = [*tags, "other_species"] if other else list(tags)
            item = LabDatasetItem(dataset=dataset, frame_index=frame_index, width=w, height=h, tags=item_tags)
            item.image.save(f"{stem}_frame_{frame_index:06d}.jpg", ContentFile(_jpeg(rgb, jpeg_quality)), save=False)
            item.save()
            objects = boxes.get(frame, [])
            LabAnnotation.objects.bulk_create([
                LabAnnotation(item=item, class_id=0, class_name=classes[0],
                              bbox_json=normalize_bbox(x1 * scale, y1 * scale, x2 * scale, y2 * scale, w, h),
                              source=LabAnnotation.Source.IMPORT)
                for x1, y1, x2, y2 in objects
            ])
            n_items += 1
            n_boxes += len(objects)
            n_other += bool(other)

        if not dataset.classes_json:
            dataset.classes_json = [{"id": 0, "name": classes[0]}]
            dataset.save(update_fields=["classes_json", "updated_at"])
        dataset.recount()

    return {
        "items": n_items,
        "boxes": n_boxes,
        "coco_frames": n_frames,
        "sampled_frames": chosen,
        "seed": seed,
        "max_side": max_side,
        "items_with_other_species": n_other,
    }
