"""Общие хелперы импортеров (вытащены, чтобы не дублировать между coco/yolo/voc)."""
from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from django.conf import settings
from django.core.files import File

from ..models import LabDataset, LabDatasetItem


def _media_path(rel: str) -> Path:
    return Path(settings.MEDIA_ROOT) / rel


def normalize_bbox(
    x1: float, y1: float, x2: float, y2: float, width: int, height: int
) -> dict:
    """Сохранить bbox в нашем формате: и normalized (0..1) и absolute pixels.

    Координаты обрезаются в допустимом диапазоне на случай разметки слегка
    за пределами кадра (частый артефакт ручной разметки в Label Studio).
    """
    if width <= 0 or height <= 0:
        # Если размеры неизвестны — сохраним только абсолютные пиксели.
        return {"abs": [float(x1), float(y1), float(x2), float(y2)], "norm": None}

    def _clip(v, lo, hi):
        return max(lo, min(hi, float(v)))

    x1 = _clip(x1, 0, width)
    x2 = _clip(x2, 0, width)
    y1 = _clip(y1, 0, height)
    y2 = _clip(y2, 0, height)
    if x2 < x1:
        x1, x2 = x2, x1
    if y2 < y1:
        y1, y2 = y2, y1
    return {
        "abs": [x1, y1, x2, y2],
        "norm": [x1 / width, y1 / height, x2 / width, y2 / height],
    }


def attach_image_from_path(
    item: LabDatasetItem, source: Path, *, copy: bool = True
) -> None:
    """Прицепить файл-изображение к LabDatasetItem.

    `copy=True` — копирует файл в media-папку датасета через Django FileField
    (стандартный storage), что корректно работает и с локальным диском, и с S3.
    """
    if not source.exists():
        return
    name = source.name
    with source.open("rb") as f:
        item.image.save(name, File(f), save=False)
    item.save(update_fields=["image"])
    if not copy and source.is_file():
        try:
            source.unlink()
        except OSError:
            pass


def bulk_recount(dataset: LabDataset) -> None:
    """Хелпер для финализации импорта: пересчитывает счётчики датасета."""
    dataset.recount()


def chunked(it: Iterable, n: int):
    """Разбить итерируемое на чанки длиной n (для bulk_create)."""
    batch = []
    for x in it:
        batch.append(x)
        if len(batch) >= n:
            yield batch
            batch = []
    if batch:
        yield batch
