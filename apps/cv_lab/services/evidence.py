"""Сравнение прогонов и выгрузка воспроизводимых материалов (ZIP).

Сравнение: несколько завершённых LabRun на одном наборе — сводная таблица
метрик и парное сравнение подсчёта по кадрам каждого прогона с первым
(«базовым»): на скольких кадрах ошибка меньше, равна, больше.

Выгрузка (evidence ZIP):
    manifest.json          — версия АСТРА, время, происхождение каждого прогона
                             (модель, SHA-256 весов, отпечаток набора,
                             параметры, пороги, железо, версии библиотек)
    summary.csv            — одна строка на прогон
    comparison.json        — сравнение (если прогонов больше одного)
    runs/<id>/per_image.csv — подсчёт по каждому кадру
    runs/<id>/<kind>.json  — все снимки метрик прогона
"""
from __future__ import annotations

import csv
import io
import json
import zipfile
from typing import Any

from django.conf import settings
from django.utils import timezone as dj_tz
from django.utils.translation import gettext

from ..metrics.image_counting import compare_paired
from ..models import LabMetricSnapshot, LabRun

SUMMARY_FIELDS = (
    "run", "model", "model_version", "dataset", "n_frames", "count_mae", "count_mape", "count_rmse",
    "count_bias", "count_n_images", "precision", "recall", "f1", "map_50", "map_50_95",
    "latency_p50_ms", "latency_p95_ms", "counting_mae_total", "counting_mape_total",
    "count_weak_share", "count_no_candidate_images",
)


def _snapshots(run: LabRun) -> dict[str, dict]:
    return {s.kind: s.data_json for s in LabMetricSnapshot.objects.filter(run=run)}


def _summary_row(run: LabRun) -> dict[str, Any]:
    s = run.summary_json or {}
    row: dict[str, Any] = {
        "run": str(run.id),
        "model": run.model_version.name,
        "model_version": run.model_version.version,
        "dataset": run.dataset.name if run.dataset is not None else "",
    }
    for key in SUMMARY_FIELDS[4:]:
        row[key] = s.get(key)
    return row


def validate_comparable(runs: list[LabRun]) -> None:
    if not runs:
        raise ValueError(gettext("Не выбрано ни одного прогона."))
    if any(r.status != LabRun.Status.COMPLETED for r in runs):
        raise ValueError(gettext("Сравнивать можно только завершённые прогоны."))
    if len({r.dataset_id for r in runs}) > 1:
        raise ValueError(gettext("Прогоны выполнены на разных наборах — сравнение по кадрам невозможно."))


def compare_runs(runs: list[LabRun]) -> dict[str, Any]:
    """Сводка метрик и парное сравнение подсчёта по кадрам с первым прогоном."""
    validate_comparable(runs)
    snaps = {r.id: _snapshots(r) for r in runs}
    base = runs[0]
    base_rows = (snaps[base.id].get("image_counting") or {}).get("per_image") or []
    paired = []
    for other in runs[1:]:
        rows = (snaps[other.id].get("image_counting") or {}).get("per_image") or []
        paired.append({"baseline": str(base.id), "run": str(other.id), **compare_paired(base_rows, rows)})
    by_tag = {
        str(r.id): (snaps[r.id].get("image_counting") or {}).get("by_tag") or {} for r in runs
    }
    return {
        "dataset": str(base.dataset_id) if base.dataset_id else None,
        "runs": [_summary_row(r) for r in runs],
        "paired_vs_baseline": paired,
        "by_tag": by_tag,
    }


def _csv(rows: list[dict], fields: tuple[str, ...] | list[str]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(fields), extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()


def build_evidence_zip(runs: list[LabRun]) -> bytes:
    """ZIP с материалами прогонов: манифест, сводка, подсчёт по кадрам, все метрики."""
    validate_comparable(runs)
    manifest = {
        "generator": "ASTRA cv_lab",
        "astra_version": settings.SPECTACULAR_SETTINGS.get("VERSION", ""),
        "generated_at": dj_tz.now().isoformat(),
        "runs": [
            {
                "id": str(r.id),
                "kind": r.kind,
                "started_at": r.started_at.isoformat() if r.started_at else None,
                "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                "provenance": (r.summary_json or {}).get("provenance"),
            }
            for r in runs
        ],
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2, default=str))
        zf.writestr("summary.csv", _csv([_summary_row(r) for r in runs], SUMMARY_FIELDS))
        if len(runs) > 1:
            zf.writestr("comparison.json", json.dumps(compare_runs(runs), ensure_ascii=False, indent=2,
                                                      default=str))
        for r in runs:
            snaps = _snapshots(r)
            per_image = (snaps.get("image_counting") or {}).get("per_image") or []
            zf.writestr(
                f"runs/{r.id}/per_image.csv",
                _csv([{**row, "tags": ";".join(row["tags"])} for row in per_image],
                     ("image", "tags", "gt", "pred", "signed_error", "abs_error")
                     + (("weak",) if per_image and "weak" in per_image[0] else ())),
            )
            for kind, data in sorted(snaps.items()):
                zf.writestr(f"runs/{r.id}/{kind}.json", json.dumps(data, ensure_ascii=False, indent=2,
                                                                   default=str))
    return buf.getvalue()
