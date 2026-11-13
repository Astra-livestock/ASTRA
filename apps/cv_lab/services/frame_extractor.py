"""Извлечение кадров из cv.UploadedVideo в LabDatasetItem.

Использует существующую утилиту apps.cv.video_processing.iter_video_frames —
не дублируем код. Кадры сохраняются как JPEG через Pillow в storage
датасета (через FileField, что работает и с локальным диском, и с S3).
"""
from __future__ import annotations

import io
import logging

from django.core.files.base import ContentFile
from django.utils.translation import gettext

from apps.cv.models import UploadedVideo
from apps.cv.video_processing import iter_video_frames, probe_video

from ..models import LabDataset, LabDatasetItem

logger = logging.getLogger(__name__)


def _rgb_to_jpeg_bytes(rgb_ndarray, quality: int = 90) -> bytes:
    """Кодировать RGB ndarray (H×W×3 uint8) в JPEG. Использует Pillow."""
    from PIL import Image

    im = Image.fromarray(rgb_ndarray)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def create_dataset_from_video(
    *,
    dataset: LabDataset,
    uploaded_video: UploadedVideo,
    every_n_frames: int = 30,
    max_frames: int | None = 200,
    jpeg_quality: int = 90,
) -> dict:
    """Извлечь кадры из видео в LabDataset.

    every_n_frames=30 при 30fps → один кадр в секунду — хороший дефолт для
    разметки сцен с овцами. max_frames защищает от случайного создания тысяч
    item'ов на длинном видео.
    """
    if not uploaded_video.file or not uploaded_video.file.path:
        raise ValueError(gettext("UploadedVideo не содержит файла."))

    meta = probe_video(uploaded_video.file.path)
    width = int(meta.width or uploaded_video.width or 0)
    height = int(meta.height or uploaded_video.height or 0)
    fps = float(meta.fps or uploaded_video.fps or 0.0)

    created = 0
    skipped = 0
    iterator = iter_video_frames(
        uploaded_video.file.path,
        frame_skip=max(1, int(every_n_frames)),
        max_frames=max_frames,
    )
    for frame_index, rgb in iterator:
        # Защита от дубликата (frame_index уже есть в датасете для того же video).
        if LabDatasetItem.objects.filter(
            dataset=dataset,
            frame_index=frame_index,
            source_video=uploaded_video,
        ).exists():
            skipped += 1
            continue
        ts = (frame_index / fps) if fps > 0 else None
        item = LabDatasetItem(
            dataset=dataset,
            frame_index=frame_index,
            timestamp_sec=ts,
            source_video=uploaded_video,
            width=width,
            height=height,
        )
        # Прикрепим JPEG напрямую через ContentFile (без временного файла).
        jpeg_bytes = _rgb_to_jpeg_bytes(rgb, quality=jpeg_quality)
        item.image.save(
            f"frame_{frame_index:06d}.jpg",
            ContentFile(jpeg_bytes),
            save=False,
        )
        item.save()
        created += 1

    dataset.recount()
    return {"created": created, "skipped": skipped, "video_id": str(uploaded_video.id)}
