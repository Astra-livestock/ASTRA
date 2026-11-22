#!/usr/bin/env python
"""
experiment_figures.py — рисунки к эксперименту YOLO11 (docs/CV.md, раздел 4.5).

Все числа берутся из ZIP-материалов `cv_evaluate` (per_image.csv,
summary.csv, manifest.json); рамки на примерах — настоящий вывод
зарегистрированных моделей (ONNX Runtime, CPU) на кадрах набора, без
какой-либо ручной правки. Кадры — из наборов CC BY 4.0, подпись с
атрибуцией обязательна (docs/DATASETS.md).

    python scripts/experiment_figures.py \
        --icaerus-zip data/experiments/icaerus/icaerus-v13-all-models.zip \
        --auth-zip data/experiments/auth-sheep/auth-sheep-all-models.zip \
        --out data/experiments/figures
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import sys
import zipfile
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Категориальные цвета (первые три слота — различимы при всех видах дальтонизма),
# эталон — нейтральный чёрный, текст — не цветом серии.
INK, INK2, GRID = "#0b0b0b", "#52514e", "#e4e3df"
SERIES = ["#2a78d6", "#eb6834", "#1baf7a"]
GT_COLOR = "#0b0b0b"


def _django():
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")
    import django

    django.setup()


def read_zip(path: Path) -> dict:
    """{run_id: {"label", "summary", "per_image": [...]}} из ZIP материалов."""
    with zipfile.ZipFile(path) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        summary = {r["run"]: r for r in csv.DictReader(io.StringIO(zf.read("summary.csv").decode("utf-8")))}
        runs = {}
        for r in manifest["runs"]:
            rid = r["id"]
            model = r["provenance"]["model"]
            rows = list(csv.DictReader(io.StringIO(zf.read(f"runs/{rid}/per_image.csv").decode("utf-8"))))
            runs[rid] = {"label": label(model["name"], model["version"]), "summary": summary[rid], "per_image": rows,
                         "model_id": model["id"]}
    return runs


def fmt2(value) -> str:
    """Два знака, половина — вверх (как в таблицах статьи): 13.065 → 13.07.

    Через Decimal из строки: float 13.065 хранится как 13.06499… и при
    обычном форматировании округлился бы вниз.
    """
    return str(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def label(name: str, version: str) -> str:
    size = "11n" if "11n" in name else "11s"
    kind = "fine-tuned" if "finetuned" in version else "COCO"
    res = version.rsplit("-", 1)[-1]
    return f"YOLO{size} {kind} {res}"


def _style(ax):
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(INK2)
    ax.tick_params(colors=INK2, labelsize=8)
    ax.grid(axis="y", color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)


def fig_counts(runs: dict, picks: list[str], out: Path) -> None:
    """Счёт по кадрам: эталон и выбранные модели (ролик 13)."""
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(7.0, 3.8), dpi=300)
    first = runs[picks[0]]["per_image"]
    x = list(range(len(first)))
    ax.plot(x, [int(r["gt"]) for r in first], color=GT_COLOR, linewidth=2, label="Reference (annotated boxes)")
    for color, rid in zip(SERIES, picks, strict=False):
        rows = runs[rid]["per_image"]
        ax.plot(x, [int(r["pred"]) for r in rows], color=color, linewidth=1.6,
                label=f"{runs[rid]['label']} (MAE {fmt2(runs[rid]['summary']['count_mae'])})")
    _style(ax)
    ax.set_xlabel("Frame of test clip 13 (9 fps)", color=INK2, fontsize=8)
    ax.set_ylabel("Sheep per frame", color=INK2, fontsize=8)
    ax.set_ylim(bottom=0)
    ax.legend(frameon=False, fontsize=7, loc="upper center", bbox_to_anchor=(0.5, -0.22), ncol=2, labelcolor=INK)
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def fig_mae(groups: list[tuple[str, dict]], out: Path) -> None:
    """MAE по кадрам для всех моделей: по панели на набор (общая шкала)."""
    import matplotlib.pyplot as plt

    order = ["YOLO11n COCO 640", "YOLO11n COCO 1280", "YOLO11s COCO 1280",
             "YOLO11n fine-tuned 1280", "YOLO11s fine-tuned 1280"]
    fig, axes = plt.subplots(1, len(groups), figsize=(7.0, 2.6), dpi=300, sharex=True)
    top = max(float(r["summary"]["count_mae"]) for _, runs in groups for r in runs.values())
    for ax, (title, runs) in zip(axes, groups, strict=True):
        by_label = {r["label"]: r["summary"]["count_mae"] for r in runs.values()}
        labels = [lb for lb in order if lb in by_label]
        vals = [float(by_label[lb]) for lb in labels]
        ax.barh(range(len(labels)), vals, color=SERIES[0], height=0.6)
        for i, (v, lb) in enumerate(zip(vals, labels, strict=True)):
            ax.text(v + top * 0.01, i, fmt2(by_label[lb]), va="center", fontsize=7, color=INK)
        ax.set_yticks(range(len(labels)), labels)
        ax.invert_yaxis()
        ax.set_title(title, fontsize=8, color=INK)
        _style(ax)
        ax.grid(axis="x", color=GRID, linewidth=0.6)
        ax.grid(axis="y", visible=False)
        ax.set_xlim(0, top * 1.18)
        ax.set_xlabel("Per-frame count MAE (sheep)", color=INK2, fontsize=8)
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def _detect(model_id: str, rgb, keep: set[int] | None):
    from apps.cv.models import ModelVersion
    from apps.cv.pipelines.registry import build_inference_backend

    mv = ModelVersion.objects.get(pk=model_id)
    cfg = dict(mv.config_json or {})
    cfg["score_threshold"] = 0.25
    mv.config_json = cfg
    backend = build_inference_backend(mv)
    dets = backend.detect(rgb)
    return [d for d in dets if keep is None or d.class_id in keep]


def _item(dataset_name: str, image_name: str):
    import numpy as np
    from PIL import Image

    from apps.cv_lab.models import LabAnnotation, LabDatasetItem

    item = LabDatasetItem.objects.get(dataset__name=dataset_name, image__endswith=image_name)
    with item.image.open("rb") as f:
        rgb = np.asarray(Image.open(f).convert("RGB"))
    gt = [a.bbox_json["abs"] for a in LabAnnotation.objects.filter(item=item)]
    return rgb, gt


def fig_example(dataset_name: str, image_name: str, panels: list[tuple[str, str, set[int] | None]],
                out: Path, line: list[list[float]] | None = None, crop: bool = False,
                letter: str | None = None) -> dict:
    """Кадр набора: эталонные рамки и вывод моделей (по панели на модель)."""
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    rgb, gt = _item(dataset_name, image_name)
    fig, axes = plt.subplots(1, len(panels), figsize=(3.6 * len(panels), 3.0), dpi=300)
    axes = [axes] if len(panels) == 1 else list(axes)
    counts = {}
    for ax, (title, model_id, keep) in zip(axes, panels, strict=True):
        dets = _detect(model_id, rgb, keep)
        counts[title] = {"reference": len(gt), "detections": len(dets)}
        ax.imshow(rgb)
        for x1, y1, x2, y2 in gt:
            ax.add_patch(Rectangle((x1, y1), x2 - x1, y2 - y1, fill=False, edgecolor="#ffffff", linewidth=0.9))
        for d in dets:
            x1, y1, x2, y2 = d.bbox
            ax.add_patch(Rectangle((x1, y1), x2 - x1, y2 - y1, fill=False, edgecolor=SERIES[1], linewidth=1.1))
        if line:
            (lx1, ly1), (lx2, ly2) = line
            ax.plot([lx1, lx2], [ly1, ly2], color=SERIES[0], linewidth=1.4, linestyle="--")
        if crop and gt:
            # Область стада: охват эталонных рамок с полями 40 %, в пределах кадра.
            xs = [v for b in gt for v in (b[0], b[2])]
            ys = [v for b in gt for v in (b[1], b[3])]
            mx, my = 0.4 * (max(xs) - min(xs)) + 20, 0.4 * (max(ys) - min(ys)) + 20
            h, w = rgb.shape[:2]
            ax.set_xlim(max(0, min(xs) - mx), min(w, max(xs) + mx))
            ax.set_ylim(min(h, max(ys) + my), max(0, min(ys) - my))
        ax.set_axis_off()
        ax.set_title(f"{title}: {len(dets)} detections / {len(gt)} reference", fontsize=7, color=INK)
    fig.tight_layout()
    if letter:
        # Метка части рисунка, на которую ссылается подпись: (a), (b).
        fig.subplots_adjust(left=0.05)
        fig.text(0.008, 0.97, f"({letter})", fontsize=10, fontweight="bold", color=INK, va="top")
    fig.savefig(out)
    plt.close(fig)
    return counts


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    p.add_argument("--icaerus-zip", type=Path, required=True)
    p.add_argument("--auth-zip", type=Path, required=True)
    p.add_argument("--icaerus-dataset", default="ICAERUS crop_23.11.23-13")
    p.add_argument("--icaerus-image", default="crop_23.11.23-13_frame_000060.jpg")
    p.add_argument("--auth-dataset", default="AUTH-Sheep sample s0")
    p.add_argument("--auth-image", default=None, help="Имя кадра (по умолчанию — кадр с медианной ошибкой).")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args(argv)
    _django()
    a.out.mkdir(parents=True, exist_ok=True)

    ica, auth = read_zip(a.icaerus_zip), read_zip(a.auth_zip)
    by = {r["label"]: rid for rid, r in ica.items()}
    picks = [by["YOLO11n fine-tuned 1280"], by["YOLO11s COCO 1280"], by["YOLO11n COCO 1280"]]
    fig_counts(ica, picks, a.out / "fig_counts_icaerus_clip13.png")
    fig_mae([("ICAERUS clip 13", ica), ("AUTH-Sheep, 200 frames", auth)],
            a.out / "fig_mae_by_dataset.png")

    ft_n, pt_s = ica[by["YOLO11n fine-tuned 1280"]]["model_id"], ica[by["YOLO11s COCO 1280"]]["model_id"]
    panels = [("YOLO11n fine-tuned", ft_n, None), ("YOLO11s COCO", pt_s, {18})]
    report = {"icaerus": fig_example(a.icaerus_dataset, a.icaerus_image, panels, a.out / "fig_example_icaerus_clip13.png",
                                     line=[[0, 540], [1440, 540]], letter="a")}
    if a.auth_image is None:
        rows = sorted(auth[next(iter(auth))]["per_image"], key=lambda r: float(r["abs_error"]))
        a.auth_image = rows[len(rows) // 2]["image"]
    report["auth_sheep"] = fig_example(a.auth_dataset, a.auth_image, panels, a.out / "fig_example_auth_sheep.png",
                                       crop=True, letter="b")
    report["frames"] = {"icaerus": a.icaerus_image, "auth_sheep": a.auth_image}
    (a.out / "figures.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
