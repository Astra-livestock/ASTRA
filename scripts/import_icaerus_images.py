#!/usr/bin/env python
"""
import_icaerus_images.py — открытые наборы ICAERUS с кадрами и YOLO-разметкой → наборы лаборатории CV.

Наборы (CC BY 4.0, см. docs/DATASETS.md):
  * sheep-conditions — Zenodo 18889623, «Drone images and their annotations of sheep
    in various conditions»: берётся тестовое подмножество авторов набора
    test/Nadir_and_oblique (479 кадров: 428 надирных из test/Nadir_only и 51 под углом);
  * goats — Zenodo 14929694, «Drone images and their annotations of goats/small
    ruminants»: 287 кадров пяти полётов на одной козьей ферме; класс назван sheep.

Кадры уменьшаются до --max-side по длинной стороне (как AUTH-Sheep); YOLO-разметка
нормирована и от этого не меняется. Кадр без файла разметки — кадр без животных:
для него создаётся пустая разметка, чтобы он попал в оценку (ложные срабатывания).
Каждое подмножество — отдельный набор лаборатории; отчёт (имена кадров, число рамок)
пишется в --report.

Использование (после scripts/fetch_eval_datasets.py):
    python scripts/import_icaerus_images.py --lab-session <uuid> \\
        --sheep-conditions D:/astra-datasets/zenodo-18889623 \\
        --goats D:/astra-datasets/zenodo-14929694 --report data/experiments/external/import.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

IMAGE_EXT = (".jpg", ".jpeg", ".png")


def _django():
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")
    import django

    django.setup()


def _resized_jpeg(src: Path, max_side: int) -> bytes:
    import io

    from PIL import Image, ImageOps

    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        scale = max_side / max(im.size)
        if scale < 1:
            im = im.resize((round(im.width * scale), round(im.height * scale)), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=95)
        return buf.getvalue()


def _pack(pairs: list[tuple[Path, str | None]], max_side: int, target: Path) -> dict:
    """[(кадр, текст YOLO-разметки или None)] → zip {images/, labels/, classes.txt}."""
    boxes = empty = 0
    names = []
    with zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("classes.txt", "sheep\n")
        for image, label in pairs:
            stem = image.stem
            zf.writestr(f"images/{stem}.jpg", _resized_jpeg(image, max_side))
            text = label or ""
            n = sum(1 for line in text.splitlines() if len(line.split()) >= 5)
            boxes += n
            empty += n == 0
            zf.writestr(f"labels/{stem}.txt", text)
            names.append({"image": image.name, "boxes": n})
    return {"items": len(pairs), "boxes": boxes, "items_without_animals": empty, "frames": names}


def sheep_conditions(root: Path) -> dict[str, list[tuple[Path, str | None]]]:
    """Тестовое подмножество авторов: надирные кадры и кадры под углом отдельно."""
    base = next(root.rglob("test")).parent
    # Надирное подмножество определяется по его файлам разметки (428 = 428 кадров).
    nadir_stems = {p.stem for p in (base / "test" / "Nadir_only" / "labels").iterdir()}
    groups: dict[str, list] = {"ICAERUS sheep-conditions nadir": [], "ICAERUS sheep-conditions oblique": []}
    sub = base / "test" / "Nadir_and_oblique"
    for image in sorted((sub / "images").iterdir()):
        if image.suffix.lower() not in IMAGE_EXT:
            continue
        label = sub / "labels" / (image.stem + ".txt")
        key = "ICAERUS sheep-conditions nadir" if image.stem in nadir_stems else "ICAERUS sheep-conditions oblique"
        groups[key].append((image, label.read_text(encoding="utf-8") if label.is_file() else None))
    return groups


def goats(root: Path) -> dict[str, list[tuple[Path, str | None]]]:
    """Пять полётов; разметка каждого — вложенный zip CVAT YOLO 1.1 (obj_train_data/image_NNNNNN.txt)."""
    groups: dict[str, list] = {}
    for flight in sorted(p for p in root.rglob("*") if p.is_dir() and (p / "images").is_dir()):
        inner = next(flight.glob("*.zip"))
        with zipfile.ZipFile(inner) as zf:
            labels = {Path(n).stem: zf.read(n).decode("utf-8") for n in zf.namelist()
                      if n.startswith("obj_train_data/") and n.endswith(".txt")}
        pairs = [(img, labels.get(img.stem)) for img in sorted((flight / "images").iterdir())
                 if img.suffix.lower() in IMAGE_EXT]
        groups[f"ICAERUS goats {flight.name.split('.')[0]}"] = pairs
    return groups


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lab-session", required=True)
    ap.add_argument("--sheep-conditions", type=Path, help="Каталог записи 18889623 (архив распакован).")
    ap.add_argument("--goats", type=Path, help="Каталог записи 14929694 (архив распакован).")
    ap.add_argument("--max-side", type=int, default=1920)
    ap.add_argument("--report", type=Path, required=True)
    a = ap.parse_args(argv)
    _django()
    from apps.cv_lab.importers.yolo import import_yolo_zip
    from apps.cv_lab.models import LabDataset, LabSession

    session = LabSession.objects.get(pk=a.lab_session)
    groups: dict[str, list] = {}
    if a.sheep_conditions:
        groups.update(sheep_conditions(a.sheep_conditions))
    if a.goats:
        groups.update(goats(a.goats))
    report = {"max_side": a.max_side, "datasets": {}}
    for name, pairs in groups.items():
        if LabDataset.objects.filter(lab_session=session, name=name).exists():
            print(f"skip {name}: уже импортирован")
            continue
        with tempfile.TemporaryDirectory() as tmp:
            packed = Path(tmp) / "set.zip"
            info = _pack(pairs, a.max_side, packed)
            dataset = LabDataset.objects.create(lab_session=session, name=name,
                                                source_kind=LabDataset.SourceKind.YOLO_ZIP)
            result = import_yolo_zip(dataset=dataset, zip_path=packed)
        info.update({"dataset": str(dataset.id), "imported": result})
        report["datasets"][name] = info
        print(f"{name}: кадров {info['items']}, рамок {info['boxes']}, без животных {info['items_without_animals']}")
    a.report.parent.mkdir(parents=True, exist_ok=True)
    old = json.loads(a.report.read_text(encoding="utf-8")) if a.report.is_file() else {"datasets": {}}
    old["datasets"].update(report["datasets"])
    old["max_side"] = a.max_side
    a.report.write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
