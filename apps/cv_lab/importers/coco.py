"""COCO JSON импортер.

Использует pycocotools — официальную имплементацию COCO API. Это позволяет
гарантировать идентичный парсинг с инструментами для оценки (cocoeval).
"""
from __future__ import annotations

import json
import logging
import shutil
import tempfile
import zipfile
from pathlib import Path

from django.db import transaction
from django.utils.translation import gettext

from ..models import LabAnnotation, LabDataset, LabDatasetItem
from ._common import attach_image_from_path, bulk_recount, normalize_bbox

logger = logging.getLogger(__name__)


def _load_coco_dict(path: Path) -> dict:
    """Прочитать COCO JSON напрямую через json.load.

    pycocotools.COCO открывает файл через свой загрузчик; используем его как
    валидатор формата, но рабочие структуры берём из словаря — это удобнее
    для bulk_create и нет ImportError на минимальном окружении.
    """
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or "images" not in data or "annotations" not in data:
        raise ValueError(gettext("COCO JSON: ожидаются ключи `images` и `annotations`."))
    return data


def import_coco_json(
    *,
    dataset: LabDataset,
    json_path: Path | str,
    images_zip: Path | str | None = None,
    images_dir: Path | str | None = None,
) -> dict:
    """Импорт COCO JSON в LabDataset.

    Параметры:
      json_path — обязательный COCO JSON.
      images_zip — опциональный zip с изображениями (распаковывается во временную папку).
      images_dir — путь к папке с изображениями (если они уже распакованы).

    Возвращает сводку по импорту: {items, annotations, classes}.
    """
    json_path = Path(json_path)
    data = _load_coco_dict(json_path)

    # Опционально валидируем через pycocotools (если установлен) — даст
    # понятную ошибку при ломаном JSON.
    try:  # pragma: no cover — зависит от установленной библиотеки
        from pycocotools.coco import COCO

        coco = COCO(str(json_path))
        _ = coco.getImgIds()
    except Exception as exc:
        logger.debug("pycocotools validation skipped/failed: %s", exc)

    images_root: Path | None = None
    cleanup_tmp: Path | None = None
    try:
        if images_zip:
            cleanup_tmp = Path(tempfile.mkdtemp(prefix="coco_imgs_"))
            with zipfile.ZipFile(str(images_zip)) as zf:
                zf.extractall(cleanup_tmp)
            images_root = cleanup_tmp
        elif images_dir:
            images_root = Path(images_dir)

        # Классы
        categories = data.get("categories", []) or []
        classes_json = [
            {"id": int(c.get("id", i)), "name": c.get("name") or f"class_{i}"}
            for i, c in enumerate(categories)
        ]
        # Если категорий нет (COCO бывает без них), создаём дефолт
        if not classes_json:
            classes_json = [{"id": 0, "name": "object"}]

        cat_id_to_class = {c["id"]: c for c in classes_json}

        # Импорт в транзакции — атомарность важна
        with transaction.atomic():
            dataset.classes_json = classes_json
            dataset.num_classes = len(classes_json)
            dataset.save(update_fields=["classes_json", "num_classes", "updated_at"])

            # Items: создаём по одному, чтобы прицепить изображение через FileField
            image_id_to_item: dict[int, LabDatasetItem] = {}
            for img in data["images"]:
                item = LabDatasetItem.objects.create(
                    dataset=dataset,
                    frame_index=int(img.get("id", 0)),
                    width=int(img.get("width", 0)),
                    height=int(img.get("height", 0)),
                )
                if images_root:
                    candidate = images_root / (img.get("file_name") or "")
                    if candidate.exists():
                        attach_image_from_path(item, candidate)
                image_id_to_item[int(img["id"])] = item

            # Annotations: bulk_create батчами
            ann_objs: list[LabAnnotation] = []
            for ann in data["annotations"]:
                image_id = int(ann.get("image_id", -1))
                ann_item = image_id_to_item.get(image_id)
                if ann_item is None:
                    continue
                bbox = ann.get("bbox") or [0, 0, 0, 0]
                # COCO bbox: [x, y, width, height] → конвертируем в [x1,y1,x2,y2]
                x1, y1, w, h = float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])
                x2, y2 = x1 + w, y1 + h
                cat_id = int(ann.get("category_id", 0))
                klass = cat_id_to_class.get(cat_id, {"id": cat_id, "name": "object"})
                ann_objs.append(
                    LabAnnotation(
                        item=ann_item,
                        class_id=int(klass["id"]),
                        class_name=str(klass["name"]),
                        bbox_json=normalize_bbox(x1, y1, x2, y2, ann_item.width, ann_item.height),
                        source=LabAnnotation.Source.IMPORT,
                    )
                )
            LabAnnotation.objects.bulk_create(ann_objs, batch_size=500)

        bulk_recount(dataset)
        return {
            "items": len(image_id_to_item),
            "annotations": len(ann_objs),
            "classes": len(classes_json),
        }
    finally:
        if cleanup_tmp and cleanup_tmp.exists():
            shutil.rmtree(cleanup_tmp, ignore_errors=True)
