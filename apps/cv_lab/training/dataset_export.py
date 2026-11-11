"""Экспорт LabDataset в формат YOLO на диск (для ultralytics.YOLO.train).

Структура:
  <out_dir>/
    data.yaml
    images/{train,val}/*.jpg
    labels/{train,val}/*.txt

Валидация — отдельная детерминированная выборка (20 % кадров по рангу хеша id), иначе
mAP после дообучения считался бы на обучающих кадрах и был бы завышен. Для
очень маленьких датасетов (< MIN_ITEMS_FOR_SPLIT) отдельной выборки нет —
это отражается флагом val_is_train в результате и в метриках задания.
"""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from django.db.models import Prefetch

from ..models import LabAnnotation, LabDataset, LabDatasetItem

logger = logging.getLogger(__name__)

VAL_FRACTION = 0.2
MIN_ITEMS_FOR_SPLIT = 5


def _validation_ids(item_ids, fraction: float) -> set:
    """Детерминированная валидационная выборка: доля fraction (минимум 1) по рангу хеша id."""
    ranked = sorted(item_ids, key=lambda i: hashlib.sha1(str(i).encode("ascii")).hexdigest())
    n_val = max(1, round(len(ranked) * fraction))
    return set(ranked[:n_val])


def export_dataset_to_yolo(dataset: LabDataset, out_dir: Path, *, val_fraction: float = VAL_FRACTION) -> dict:
    """Экспортировать датасет. Возвращает пути и счётчики (см. ключи результата)."""
    out_dir = Path(out_dir)
    for split in ("train", "val"):
        (out_dir / "images" / split).mkdir(parents=True, exist_ok=True)
        (out_dir / "labels" / split).mkdir(parents=True, exist_ok=True)

    classes = dataset.classes_json or [{"id": 0, "name": "sheep"}]
    class_id_to_idx = {int(c.get("id", i)): i for i, c in enumerate(classes)}

    items = list(
        LabDatasetItem.objects.filter(dataset=dataset).exclude(image="").order_by("frame_index", "id")
        .prefetch_related(Prefetch("annotations", queryset=LabAnnotation.objects.order_by("id")))
    )
    val_ids = _validation_ids([i.id for i in items], val_fraction) if len(items) >= MIN_ITEMS_FOR_SPLIT else set()
    counts = {"train": 0, "val": 0}
    n_labels = 0
    skipped_unknown_class = 0

    for item in items:
        try:
            with item.image.open("rb") as f:
                img_bytes = f.read()
        except Exception as exc:  # noqa: BLE001 — один нечитаемый кадр не срывает экспорт
            logger.warning("Failed to read image for item %s: %s", item.id, exc)
            continue
        split = "val" if item.id in val_ids else "train"
        suffix = Path(item.image.name).suffix.lower() or ".jpg"
        stem = f"item_{item.id.hex}"
        (out_dir / "images" / split / f"{stem}{suffix}").write_bytes(img_bytes)
        counts[split] += 1

        lines = []
        for ann in item.annotations.all():
            norm = (ann.bbox_json or {}).get("norm")
            if not norm or len(norm) < 4:
                continue
            cls_idx = class_id_to_idx.get(int(ann.class_id))
            if cls_idx is None:
                skipped_unknown_class += 1
                continue
            x1, y1, x2, y2 = (float(v) for v in norm[:4])
            w, h = max(0.0, x2 - x1), max(0.0, y2 - y1)
            lines.append(f"{cls_idx} {(x1 + x2) / 2:.6f} {(y1 + y2) / 2:.6f} {w:.6f} {h:.6f}")
            n_labels += 1
        (out_dir / "labels" / split / f"{stem}.txt").write_text("\n".join(lines), encoding="utf-8")

    if skipped_unknown_class:
        logger.warning("Dataset %s: %d annotations with unknown class skipped", dataset.id, skipped_unknown_class)

    val_is_train = counts["val"] == 0
    names_block = "\n".join(f"  {i}: {json.dumps(str(c.get('name', 'object')), ensure_ascii=False)}"
                            for i, c in enumerate(classes))
    yaml_path = out_dir / "data.yaml"
    yaml_path.write_text(
        f"path: {json.dumps(out_dir.resolve().as_posix())}\n"
        f"train: images/train\n"
        f"val: {'images/train' if val_is_train else 'images/val'}\n"
        f"names:\n{names_block}\n",
        encoding="utf-8",
    )
    return {
        "data_yaml": str(yaml_path),
        "n_images": counts["train"] + counts["val"],
        "n_train": counts["train"],
        "n_val": counts["val"],
        "val_is_train": val_is_train,
        "n_labels": n_labels,
        "skipped_unknown_class": skipped_unknown_class,
        "class_names": [str(c.get("name", "object")) for c in classes],
    }
