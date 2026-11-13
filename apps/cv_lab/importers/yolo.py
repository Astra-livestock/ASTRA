"""YOLO импортер: ожидает zip с {images/*.jpg, labels/*.txt[, classes.txt | data.yaml]}.

Использует supervision.DetectionDataset для валидации формата, но финальную
загрузку в БД делаем самостоятельно, чтобы корректно прикрепить изображения
через Django FileField (storage-agnostic) и не строить ORM в супервизоре.
"""
from __future__ import annotations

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


def _load_classes(extract_root: Path) -> list[dict]:
    """Прочитать список классов из data.yaml/classes.txt.

    Поддерживаем оба распространённых формата:
      classes.txt — по одному имени на строку (как Label Studio экспорт),
      data.yaml — Ultralytics YOLO формат с `names:` секцией.
    """
    # Сначала data.yaml
    for yaml_name in ("data.yaml", "dataset.yaml", "config.yaml"):
        yaml_path = extract_root / yaml_name
        if yaml_path.exists():
            try:
                import yaml  # PyYAML — поставляется с pip install ultralytics

                with yaml_path.open("r", encoding="utf-8") as f:
                    data = yaml.safe_load(f) or {}
                names = data.get("names")
                if isinstance(names, dict):
                    return [
                        {"id": int(k), "name": str(v)} for k, v in sorted(names.items())
                    ]
                if isinstance(names, list):
                    return [{"id": i, "name": str(n)} for i, n in enumerate(names)]
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed to parse %s: %s", yaml_path, exc)

    # Иначе classes.txt
    for txt_name in ("classes.txt", "labels.txt", "obj.names"):
        txt_path = extract_root / txt_name
        if txt_path.exists():
            with txt_path.open("r", encoding="utf-8") as f:
                lines = [ln.strip() for ln in f if ln.strip()]
            return [{"id": i, "name": n} for i, n in enumerate(lines)]

    return [{"id": 0, "name": "object"}]


def _image_size(path: Path) -> tuple[int, int]:
    """Размер картинки через Pillow (он гарантированно есть в requirements)."""
    try:
        from PIL import Image

        with Image.open(str(path)) as im:
            return im.width, im.height
    except Exception:  # noqa: BLE001
        return 0, 0


def _find_image_for_label(labels_path: Path, images_root: Path) -> Path | None:
    """Найти изображение, соответствующее labels/<stem>.txt."""
    stem = labels_path.stem
    for ext in (".jpg", ".jpeg", ".png", ".bmp", ".webp"):
        candidate = images_root / (stem + ext)
        if candidate.exists():
            return candidate
        # YOLO часто кладёт subdir train/val
        for sub in ("train", "val", "test"):
            c2 = images_root / sub / (stem + ext)
            if c2.exists():
                return c2
    return None


def import_yolo_zip(*, dataset: LabDataset, zip_path: Path | str) -> dict:
    """Импорт YOLO-zip в LabDataset.

    Возвращает: {items, annotations, classes}.
    """
    zip_path = Path(zip_path)
    tmp = Path(tempfile.mkdtemp(prefix="yolo_imp_"))
    try:
        with zipfile.ZipFile(str(zip_path)) as zf:
            zf.extractall(tmp)

        classes_json = _load_classes(tmp)
        cat_id_to_class = {int(c["id"]): c for c in classes_json}

        # Найдём labels/ директорию (она может быть на верхнем уровне или внутри train/val).
        labels_dirs = list(tmp.rglob("labels"))
        if not labels_dirs:
            raise ValueError(gettext("YOLO zip: не найдена папка labels/"))
        # Images root — обычно labels/../images
        with transaction.atomic():
            dataset.classes_json = classes_json
            dataset.num_classes = len(classes_json)
            dataset.save(update_fields=["classes_json", "num_classes", "updated_at"])

            total_items = 0
            ann_objs: list[LabAnnotation] = []
            for labels_dir in labels_dirs:
                images_root = labels_dir.parent / "images"
                if not images_root.exists():
                    images_root = labels_dir.parent
                for label_file in sorted(labels_dir.rglob("*.txt")):
                    image_path = _find_image_for_label(label_file, images_root)
                    if image_path is None:
                        logger.debug("YOLO: no image for %s", label_file)
                        continue
                    width, height = _image_size(image_path)
                    item = LabDatasetItem.objects.create(
                        dataset=dataset,
                        frame_index=total_items,
                        width=width,
                        height=height,
                    )
                    attach_image_from_path(item, image_path)
                    total_items += 1

                    # Распарсить YOLO-разметку: class cx cy w h (нормированные).
                    with label_file.open("r", encoding="utf-8") as f:
                        for line in f:
                            parts = line.strip().split()
                            if len(parts) < 5:
                                continue
                            cls_id = int(float(parts[0]))
                            cx, cy, w_norm, h_norm = (float(x) for x in parts[1:5])
                            x1 = (cx - w_norm / 2) * width
                            y1 = (cy - h_norm / 2) * height
                            x2 = (cx + w_norm / 2) * width
                            y2 = (cy + h_norm / 2) * height
                            klass = cat_id_to_class.get(
                                cls_id, {"id": cls_id, "name": "object"}
                            )
                            ann_objs.append(
                                LabAnnotation(
                                    item=item,
                                    class_id=cls_id,
                                    class_name=str(klass["name"]),
                                    bbox_json=normalize_bbox(
                                        x1, y1, x2, y2, width, height
                                    ),
                                    source=LabAnnotation.Source.IMPORT,
                                )
                            )

            LabAnnotation.objects.bulk_create(ann_objs, batch_size=500)

        bulk_recount(dataset)
        return {
            "items": total_items,
            "annotations": len(ann_objs),
            "classes": len(classes_json),
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
