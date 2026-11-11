"""Перенос DifficultFrame → LabDatasetItem.

Позволяет накапливать сложные кадры (низкая confidence, id-switch и т.п.)
для последующей разметки и дообучения.
"""
from __future__ import annotations

import logging

from django.core.files.base import ContentFile

from apps.cv.models import DifficultFrame

from ..models import LabDataset, LabDatasetItem

logger = logging.getLogger(__name__)


def promote_difficult_frames(
    *,
    dataset: LabDataset,
    reason: str | None = None,
    only_unreviewed: bool = True,
    limit: int = 200,
) -> dict:
    """Перенести DifficultFrame в LabDatasetItem.

    Каждый DifficultFrame.preview_image (если есть) копируется в LabDatasetItem.image,
    detections_json не используется (это псевдо-разметка — оператор должен сам
    разметить через аннотатор).
    """
    tenant = dataset.lab_session.tenant
    qs = DifficultFrame.objects.filter(tenant=tenant)
    if reason:
        qs = qs.filter(reason=reason)
    if only_unreviewed:
        qs = qs.filter(is_reviewed=False)
    qs = qs.order_by("-created_at")[:limit]

    created = 0
    skipped = 0
    for df in qs:
        # Дедупликация: если уже есть item с тем же frame_index + uploaded_video — пропускаем.
        existing = LabDatasetItem.objects.filter(
            dataset=dataset,
            frame_index=df.frame_index,
            source_video=df.uploaded_video,
        ).exists()
        if existing:
            skipped += 1
            continue

        item = LabDatasetItem(
            dataset=dataset,
            frame_index=df.frame_index,
            timestamp_sec=df.timestamp_sec,
            source_video=df.uploaded_video,
            width=0,
            height=0,
        )
        if df.preview_image and df.preview_image.name:
            try:
                with df.preview_image.open("rb") as f:
                    content = f.read()
                # Имя файла генерим заново
                item.image.save(f"df_{df.id}.jpg", ContentFile(content), save=False)
                # Размер можно вычислить через Pillow
                import io as _io

                from PIL import Image

                im = Image.open(_io.BytesIO(content))
                item.width, item.height = im.width, im.height
            except Exception as exc:  # noqa: BLE001
                logger.warning("DifficultFrame %s: failed to copy preview: %s", df.id, exc)
        item.save()
        created += 1

    dataset.recount()
    return {"created": created, "skipped": skipped, "scanned": qs.count() if hasattr(qs, "count") else None}
