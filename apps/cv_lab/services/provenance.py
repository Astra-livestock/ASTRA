"""Происхождение прогона: среда, веса, набор данных, параметры.

Всё, что нужно, чтобы по сохранённому прогону восстановить, на чём и чем он
был получен: SHA-256 файла весов, отпечаток набора (кадры и разметка),
версии библиотек и железо. Хранится в LabRun.summary_json["provenance"] и
попадает в манифест выгрузки.
"""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from django.conf import settings

logger = logging.getLogger(__name__)

CHUNK = 1024 * 1024


def file_sha256(path: str | Path | None) -> str | None:
    """SHA-256 файла или None, если файла нет (эвристика, удалённые веса)."""
    if not path:
        return None
    p = Path(path)
    if not p.is_absolute():
        p = Path(settings.MEDIA_ROOT) / p
    if not p.is_file():
        return None
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def dataset_fingerprint(dataset) -> dict[str, Any]:
    """Отпечаток набора: число кадров/рамок и SHA-256 от упорядоченного содержимого.

    В хэш входят имена файлов кадров, размеры, теги и все рамки разметки —
    изменение любой из них меняет отпечаток, порядок вставки не влияет.
    """
    from ..models import LabAnnotation, LabDatasetItem

    h = hashlib.sha256()
    items = LabDatasetItem.objects.filter(dataset=dataset).order_by("frame_index", "id")
    n_items = 0
    for it in items.values("id", "frame_index", "image", "width", "height", "tags", "gt_count"):
        n_items += 1
        h.update(repr((it["frame_index"], Path(it["image"] or "").name, it["width"], it["height"],
                       sorted(it["tags"] or []), it["gt_count"])).encode())
    anns = (
        LabAnnotation.objects.filter(item__dataset=dataset)
        .order_by("item__frame_index", "class_id", "bbox_json")
        .values_list("item__frame_index", "class_id", "bbox_json")
    )
    rows = sorted(
        (fi, cid, tuple(round(float(v), 2) for v in (bbox or {}).get("abs", [])))
        for fi, cid, bbox in anns
    )
    for row in rows:
        h.update(repr(row).encode())
    return {"n_items": n_items, "n_annotations": len(rows), "sha256": h.hexdigest()}


def _compact_system() -> dict[str, Any]:
    import platform

    from .system_info import get_system_snapshot

    snap = get_system_snapshot()
    cpu = snap.get("cpu") or {}
    gpu = snap.get("gpu") or {}
    return {
        "collected_at": snap.get("collected_at"),
        "environment": snap.get("environment"),
        "cpu": {
            "processor": platform.processor() or None,
            "cores_physical": cpu.get("cpu_count_physical"),
            "cores_logical": cpu.get("cpu_count_logical"),
            "ram_total_mb": cpu.get("ram_total_mb"),
        },
        "gpu": {
            "available": bool(gpu.get("available")),
            "devices": [
                {"name": d.get("name"), "memory_total_mb": d.get("memory_total_mb")}
                for d in gpu.get("devices") or []
            ],
        },
        "torch": snap.get("torch"),
        "onnxruntime": snap.get("onnxruntime"),
        "libraries": snap.get("libraries"),
    }


def run_provenance(run, *, effective_config: dict, class_policy: dict, thresholds: dict) -> dict[str, Any]:
    """Снимок происхождения для LabRun."""
    from apps.cv.services import software_versions

    mv = run.model_version
    try:
        system = _compact_system()
    except Exception as exc:  # noqa: BLE001 — снимок среды не должен ронять прогон
        logger.warning("system snapshot failed: %s", exc)
        system = {"error": str(exc)[:200]}
    result = {
        "model": {
            "id": str(mv.id),
            "name": mv.name,
            "version": mv.version,
            "weights_path": mv.weights_path or "",
            "weights_sha256": file_sha256(mv.weights_path),
            "effective_config": effective_config,
        },
        "dataset": (
            {"id": str(run.dataset_id), "name": run.dataset.name, **dataset_fingerprint(run.dataset)}
            if run.dataset_id else None
        ),
        "params": run.params_json or {},
        "class_policy": class_policy,
        "thresholds": thresholds,
        "software": software_versions(),
        "system": system,
    }
    # Только JSON-совместимые значения: снимок пишется в JSONField и в манифест.
    return json.loads(json.dumps(result, default=str))
