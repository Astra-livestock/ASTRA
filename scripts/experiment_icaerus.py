#!/usr/bin/env python
"""
experiment_icaerus.py — воспроизводимый эксперимент YOLO11 на открытом наборе ICAERUS.

Набор: «Drone videos and their annotations of passing sheep» (Institut de
l'Elevage, ICAERUS, CC BY 4.0, DOI 10.5281/zenodo.12094356), см. docs/DATASETS.md.
Разбиение по видео (соседние кадры одного ролика почти одинаковы):
    обучение — ролики 8 и 10, валидация — ролик 12, тест — ролик 13.
Перекрёстная проверка «один ролик — тест» (--fold 8|10|12|13): тест — ролик
fold, валидация — предыдущий ролик по кругу 8 → 10 → 12 → 13, обучение — два
оставшихся. Фолд 13 совпадает с основным разбиением.

Порядок (подробно — docs/CV.md, раздел 4.5):
  1. python scripts/fetch_eval_datasets.py
  2. python manage.py cv_import_mot … (по ролику на набор, линия y = 540)
  3. python scripts/experiment_icaerus.py export-yolo --out data/experiments/icaerus/yolo
  4. в GPU-контейнере (scripts/experiment_gpu.Dockerfile):
       python scripts/experiment_icaerus.py export-onnx --weights data/models/yolo11n.pt --imgsz 1280 --out …
       python scripts/experiment_icaerus.py train --weights data/models/yolo11n.pt --data …/data.yaml --out …
  5. python scripts/experiment_icaerus.py register --onnx …/model.onnx --name … --version …
  6. python manage.py cv_evaluate --dataset <тест> --model … --out …zip

Обучение — на GPU; инференс и все метрики — ONNX Runtime на CPU, как в
поставляемой системе. Шаги 3, 5 используют Django (база АСТРА), шаги 4 —
только Ultralytics и PyTorch.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VIDEOS = ("8", "10", "12", "13")
SPLITS = {"train": ("8", "10"), "val": ("12",), "test": ("13",)}


def splits_for(fold: str) -> dict:
    """Разбиение фолда: тест — fold, валидация — предыдущий ролик по кругу, обучение — остальные."""
    i = VIDEOS.index(fold)
    val = VIDEOS[i - 1]
    return {"train": tuple(v for v in VIDEOS if v not in (fold, val)), "val": (val,), "test": (fold,)}
DATASET_PREFIX = "ICAERUS crop_23.11.23-"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _django():
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")
    import django

    django.setup()


# ---------------------------------------------------------------------------
# 3. Наборы лаборатории → YOLO (разбиение по видео)
# ---------------------------------------------------------------------------
def export_yolo(out: Path, fold: str = "13") -> dict:
    _django()
    splits = splits_for(fold)
    from apps.cv_lab.models import LabAnnotation, LabDataset, LabDatasetItem

    counts = {}
    for split in ("train", "val"):
        (out / "images" / split).mkdir(parents=True, exist_ok=True)
        (out / "labels" / split).mkdir(parents=True, exist_ok=True)
        n_img = n_box = 0
        for video in splits[split]:
            ds = LabDataset.objects.get(name=f"{DATASET_PREFIX}{video}")
            for item in LabDatasetItem.objects.filter(dataset=ds).exclude(image="").order_by("frame_index"):
                stem = f"v{video}_f{item.frame_index:06d}"
                with item.image.open("rb") as f:
                    (out / "images" / split / f"{stem}.jpg").write_bytes(f.read())
                lines = []
                for ann in LabAnnotation.objects.filter(item=item).order_by("id"):
                    x1, y1, x2, y2 = ann.bbox_json["norm"]
                    lines.append(f"0 {(x1 + x2) / 2:.6f} {(y1 + y2) / 2:.6f} {x2 - x1:.6f} {y2 - y1:.6f}")
                (out / "labels" / split / f"{stem}.txt").write_text("\n".join(lines), encoding="utf-8")
                n_img += 1
                n_box += len(lines)
        counts[split] = {"videos": list(splits[split]), "images": n_img, "boxes": n_box}
    # Без ключа path Ultralytics берёт каталог самого data.yaml: каталог
    # переносим и одинаково читается на хосте и в контейнере обучения.
    (out / "data.yaml").write_text("train: images/train\nval: images/val\nnames:\n  0: sheep\n",
                                   encoding="utf-8")
    (out / "split.json").write_text(json.dumps({"fold": fold, "splits": splits, "counts": counts}, indent=2), encoding="utf-8")
    return counts


# ---------------------------------------------------------------------------
# 4. В GPU-контейнере: экспорт в ONNX и дообучение
# ---------------------------------------------------------------------------
def _environment() -> dict:
    import torch
    import ultralytics

    cuda = torch.cuda.is_available()
    return {
        "python": platform.python_version(),
        "torch": torch.__version__,
        "cuda": torch.version.cuda,
        "ultralytics": ultralytics.__version__,
        "device": torch.cuda.get_device_name(0) if cuda else platform.processor() or "cpu",
    }


NMS_FREE_FAMILIES = ("yolov10", "yolo26")  # головы «один к одному»: NMS не нужен


def _family(model, fallback: str = "") -> str:
    """Поколение модели (yolov5nu → yolov5, yolo26s → yolo26).

    Берётся из yaml модели; у старых весов (YOLOv8) имени yaml нет — тогда из
    имени исходных весов (fallback).
    """
    import re

    stem = Path(str(model.model.yaml.get("yaml_file") or fallback)).stem.lower()
    return re.sub(r"[nsmlx]u?$", "", stem)


def export_onnx(weights: Path, imgsz: int, out: Path, base_weights: Path | None = None) -> dict:
    """Экспорт весов в ONNX (фиксированный вход imgsz × imgsz, opset 17) + имена классов.

    YOLOv10 и YOLO26 экспортируются так, как задуманы, — без NMS (end2end): выход
    [1, 300, 6] с готовыми рамками. Остальные — обычный выход [1, 4 + nc, N] и NMS в АСТРА.
    """
    from ultralytics import YOLO

    out.mkdir(parents=True, exist_ok=True)
    model = YOLO(str(weights))
    family = _family(model, fallback=(base_weights or weights).name)
    if not family:
        raise ValueError(f"Не удалось определить поколение модели по {weights}")
    end2end = family in NMS_FREE_FAMILIES
    kwargs = {"end2end": True} if end2end else {}
    exported = Path(model.export(format="onnx", imgsz=imgsz, opset=17, dynamic=False, simplify=False, **kwargs))
    target = out / "model.onnx"
    target.write_bytes(exported.read_bytes())
    meta = {
        "source_weights": str(weights),
        "source_sha256": sha256(weights),
        "onnx_sha256": sha256(target),
        "imgsz": imgsz,
        "family": family,
        "output_format": "yolo_end2end" if end2end else "yolo",
        "class_names": {str(k): v for k, v in model.names.items()},
        "environment": _environment(),
    }
    (out / "export.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def train(weights: Path, data: Path, out: Path, *, epochs: int, imgsz: int, batch: int, seed: int) -> dict:
    """Дообучение с фиксированным seed; лучшая эпоха — по критерию Ultralytics (fitness)."""
    import csv

    from ultralytics import YOLO

    # Абсолютный путь: относительный Ultralytics помещает в runs/detect/.
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    params = {"epochs": epochs, "imgsz": imgsz, "batch": batch, "seed": seed, "deterministic": True,
              "patience": epochs, "workers": 2}
    model = YOLO(str(weights))
    model.train(data=str(data), project=str(out), name="run", exist_ok=True, verbose=False, **params)
    best = out / "run" / "weights" / "best.pt"
    rows = list(csv.DictReader((out / "run" / "results.csv").open(encoding="utf-8")))

    def fitness(r):
        return 0.1 * float(r["metrics/mAP50(B)"]) + 0.9 * float(r["metrics/mAP50-95(B)"])

    best_row = max(rows, key=fitness)
    onnx = export_onnx(best, imgsz, out / "onnx", base_weights=weights)
    meta = {
        "base_weights": str(weights),
        "base_sha256": sha256(weights),
        "data": str(data),
        "params": params,
        "epochs_run": len(rows),
        "best_epoch": int(float(best_row["epoch"])),
        "best_val": {"map50": float(best_row["metrics/mAP50(B)"]), "map50_95": float(best_row["metrics/mAP50-95(B)"]),
                     "precision": float(best_row["metrics/precision(B)"]),
                     "recall": float(best_row["metrics/recall(B)"])},
        "best_pt_sha256": sha256(best),
        "onnx": onnx,
        "environment": _environment(),
    }
    (out / "train.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


# ---------------------------------------------------------------------------
# 5. Регистрация ONNX-модели в АСТРА
# ---------------------------------------------------------------------------
def register(onnx: Path, name: str, version: str, keep_classes: list[int], tenant_of_dataset: str) -> str:
    _django()
    from django.conf import settings

    from apps.cv.models import ModelVersion
    from apps.cv_lab.models import LabDataset

    meta = json.loads((onnx.parent / "export.json").read_text(encoding="utf-8"))
    tenant = LabDataset.objects.get(name=tenant_of_dataset).lab_session.tenant
    # Веса читаются через хранилище — путь относительно MEDIA_ROOT.
    relative = f"cv_models/experiments/{name}-{version}.onnx"
    target = Path(settings.MEDIA_ROOT) / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(onnx.read_bytes())
    mv, _ = ModelVersion.objects.update_or_create(
        tenant=tenant, name=name, version=version,
        defaults={
            "task": ModelVersion.Task.DETECTION, "framework": "onnx", "device": "cpu",
            "weights_path": relative, "status": ModelVersion.Status.DRAFT,
            "config_json": {"output_format": meta.get("output_format", "yolo"), "input_size": meta["imgsz"], "class_names": meta["class_names"],
                            "keep_classes": keep_classes, "onnx_sha256": meta["onnx_sha256"],
                            "source_sha256": meta["source_sha256"], "export_environment": meta["environment"]},
        })
    return str(mv.id)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export-yolo")
    e.add_argument("--out", type=Path, required=True)
    e.add_argument("--fold", choices=VIDEOS, default="13", help="Тестовый ролик (перекрёстная проверка по роликам)")
    o = sub.add_parser("export-onnx")
    o.add_argument("--weights", type=Path, required=True)
    o.add_argument("--imgsz", type=int, default=1280)
    o.add_argument("--out", type=Path, required=True)
    t = sub.add_parser("train")
    t.add_argument("--weights", type=Path, required=True)
    t.add_argument("--data", type=Path, required=True)
    t.add_argument("--out", type=Path, required=True)
    t.add_argument("--epochs", type=int, default=50)
    t.add_argument("--imgsz", type=int, default=1280)
    t.add_argument("--batch", type=int, default=4)
    t.add_argument("--seed", type=int, default=0)
    r = sub.add_parser("register")
    r.add_argument("--onnx", type=Path, required=True)
    r.add_argument("--name", required=True)
    r.add_argument("--version", required=True)
    r.add_argument("--keep-classes", default="", help="ID классов через запятую (COCO: 18)")
    r.add_argument("--dataset", default=f"{DATASET_PREFIX}13", help="Набор, хозяйству которого принадлежит модель")
    a = p.parse_args(argv)

    if a.cmd == "export-yolo":
        result = export_yolo(a.out, a.fold)
    elif a.cmd == "export-onnx":
        result = export_onnx(a.weights, a.imgsz, a.out)
    elif a.cmd == "train":
        result = train(a.weights, a.data, a.out, epochs=a.epochs, imgsz=a.imgsz, batch=a.batch, seed=a.seed)
    else:
        keep = [int(x) for x in a.keep_classes.split(",") if x.strip()]
        result = {"model_version": register(a.onnx, a.name, a.version, keep, a.dataset)}
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
