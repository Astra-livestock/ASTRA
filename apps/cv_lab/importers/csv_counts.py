"""CSV импортер счётчиков для counting-метрик.

Ожидаемый формат CSV (UTF-8 или UTF-8-BOM):
    video_id,gt_count_in,gt_count_out[,notes]

Где video_id — UUID существующего cv.UploadedVideo. Запись с неизвестным
video_id пропускается с предупреждением (не ошибка — нормально для
импорта смешанного набора).
"""
from __future__ import annotations

import csv
import io
import logging
from io import StringIO
from pathlib import Path

from django.db import transaction

from ..models import LabCountingGT, LabDataset

logger = logging.getLogger(__name__)


def _open_csv_reader(source: Path | str | io.TextIOBase):
    """Открыть CSV из пути или файлоподобного объекта. Поддерживает UTF-8/UTF-8-BOM."""
    if hasattr(source, "read"):
        text = source.read()
        if isinstance(text, bytes):
            text = text.decode("utf-8-sig", errors="replace")
        # Если StringIO передан с BOM-символом (U+FEFF) — снимаем его вручную.
        # csv.DictReader сам по себе BOM не отрывает, и тогда первый ключ
        # становится "﻿video_id" вместо "video_id".
        if isinstance(text, str) and text.startswith("﻿"):
            text = text[1:]
        return csv.DictReader(StringIO(text))

    path = Path(source)
    f = path.open("r", encoding="utf-8-sig", newline="")
    return csv.DictReader(f)


def import_csv_counts(*, dataset: LabDataset, csv_source) -> dict:
    """Импорт CSV счётчиков. Возвращает {created, skipped}."""
    from apps.cv.models import UploadedVideo  # внутри: избегаем циклов

    created = 0
    skipped = 0
    reader = _open_csv_reader(csv_source)

    with transaction.atomic():
        for row in reader:
            vid_raw = (row.get("video_id") or row.get("id") or "").strip()
            if not vid_raw:
                skipped += 1
                continue
            try:
                gt_in = int(row.get("gt_count_in") or row.get("count_in") or 0)
                gt_out = int(row.get("gt_count_out") or row.get("count_out") or 0)
            except (TypeError, ValueError):
                skipped += 1
                continue
            # Проверим UUID — иначе .get() падает с ValidationError, не DoesNotExist.
            try:
                import uuid as _uuid

                _uuid.UUID(str(vid_raw))
            except (ValueError, TypeError):
                logger.warning("CSV counts: invalid UUID '%s'", vid_raw)
                skipped += 1
                continue
            try:
                video = UploadedVideo.objects.get(
                    pk=vid_raw, tenant=dataset.lab_session.tenant
                )
            except UploadedVideo.DoesNotExist:
                logger.warning("CSV counts: video %s not found in tenant", vid_raw)
                skipped += 1
                continue

            LabCountingGT.objects.create(
                dataset=dataset,
                source_video=video,
                gt_count_in=gt_in,
                gt_count_out=gt_out,
                gt_total=gt_in + gt_out,
                notes=(row.get("notes") or "")[:1000],
            )
            created += 1

    return {"created": created, "skipped": skipped}
