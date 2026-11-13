"""Pascal VOC импортер: zip с {Annotations/*.xml, JPEGImages/*.jpg}.

XML-разметка читается через defusedxml — он уже стоит в проекте (защищает
от XXE и billion-laughs атак, что важно для административных загрузок).
"""
from __future__ import annotations

import logging
import shutil
import tempfile
import zipfile
from pathlib import Path

from defusedxml import ElementTree as ET  # noqa: N817 — ET: стандартная конвенция для ElementTree
from django.db import transaction
from django.utils.translation import gettext

from ..models import LabAnnotation, LabDataset, LabDatasetItem
from ._common import attach_image_from_path, bulk_recount, normalize_bbox

logger = logging.getLogger(__name__)


def _parse_voc_xml(xml_path: Path) -> tuple[int, int, list[dict]]:
    """Прочитать VOC XML: возвращает (width, height, [{class, x1,y1,x2,y2}, ...])."""
    tree = ET.parse(str(xml_path))
    root = tree.getroot()
    size = root.find("size")
    width = int(size.findtext("width", "0") or 0) if size is not None else 0
    height = int(size.findtext("height", "0") or 0) if size is not None else 0
    objects = []
    for obj in root.findall("object"):
        cls_name = (obj.findtext("name") or "object").strip()
        b = obj.find("bndbox")
        if b is None:
            continue
        try:
            x1 = float(b.findtext("xmin", "0") or 0)
            y1 = float(b.findtext("ymin", "0") or 0)
            x2 = float(b.findtext("xmax", "0") or 0)
            y2 = float(b.findtext("ymax", "0") or 0)
        except ValueError:
            continue
        objects.append({"name": cls_name, "x1": x1, "y1": y1, "x2": x2, "y2": y2})
    return width, height, objects


def import_pascal_voc_zip(*, dataset: LabDataset, zip_path: Path | str) -> dict:
    """Импорт Pascal VOC zip. Возвращает {items, annotations, classes}."""
    zip_path = Path(zip_path)
    tmp = Path(tempfile.mkdtemp(prefix="voc_imp_"))
    try:
        with zipfile.ZipFile(str(zip_path)) as zf:
            zf.extractall(tmp)

        # Найдём Annotations/
        ann_dirs = list(tmp.rglob("Annotations"))
        if not ann_dirs:
            raise ValueError(gettext("Pascal VOC zip: не найдена папка Annotations/"))
        ann_dir = ann_dirs[0]
        images_dir = ann_dir.parent / "JPEGImages"
        if not images_dir.exists():
            images_dir = ann_dir.parent  # fallback

        with transaction.atomic():
            # Соберём все классы по proходу
            classes_seen: dict[str, int] = {}
            items_data: list[tuple[Path, int, int, list[dict]]] = []
            for xml_file in sorted(ann_dir.rglob("*.xml")):
                w, h, objects = _parse_voc_xml(xml_file)
                for o in objects:
                    if o["name"] not in classes_seen:
                        classes_seen[o["name"]] = len(classes_seen)
                items_data.append((xml_file, w, h, objects))

            classes_json = [
                {"id": cls_id, "name": name}
                for name, cls_id in sorted(classes_seen.items(), key=lambda x: x[1])
            ] or [{"id": 0, "name": "object"}]

            dataset.classes_json = classes_json
            dataset.num_classes = len(classes_json)
            dataset.save(update_fields=["classes_json", "num_classes", "updated_at"])

            ann_objs: list[LabAnnotation] = []
            total_items = 0
            for xml_file, w, h, objects in items_data:
                stem = xml_file.stem
                image_path = None
                for ext in (".jpg", ".jpeg", ".png", ".bmp"):
                    cand = images_dir / (stem + ext)
                    if cand.exists():
                        image_path = cand
                        break
                item = LabDatasetItem.objects.create(
                    dataset=dataset,
                    frame_index=total_items,
                    width=w,
                    height=h,
                )
                if image_path:
                    attach_image_from_path(item, image_path)
                total_items += 1

                for o in objects:
                    cls_id = classes_seen.get(o["name"], 0)
                    ann_objs.append(
                        LabAnnotation(
                            item=item,
                            class_id=cls_id,
                            class_name=o["name"],
                            bbox_json=normalize_bbox(
                                o["x1"], o["y1"], o["x2"], o["y2"], w, h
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
