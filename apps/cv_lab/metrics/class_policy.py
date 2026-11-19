"""Сопоставление классов модели с классами разметки перед подсчётом метрик.

Предобученная на COCO модель выдаёт овцу как класс 18, а в разметке набора
овца — класс 0. Без сопоставления все рамки модели считались бы ложными, и
mAP предобученной модели был бы около нуля независимо от качества.

Параметры прогона (LabRun.params_json):
    keep_classes    — список ID классов модели, которые участвуют в оценке
                      (остальные предсказания отбрасываются). Пусто — все.
    class_map       — {ID класса модели: ID класса разметки}, например {"18": 0}.
    class_agnostic  — сравнивать только рамки, без учёта класса (все классы
                      и у модели, и у разметки становятся 0).
    gt_keep_classes — список ID классов разметки, которые участвуют в оценке
                      (например, только овцы из набора, где есть ещё козы).
"""
from __future__ import annotations

from typing import Any


def _id_set(values) -> set[int] | None:
    if not values:
        return None
    return {int(v) for v in values}


def class_policy_from_params(params: dict | None) -> dict[str, Any]:
    params = params or {}
    raw_map = params.get("class_map") or {}
    return {
        "keep_classes": sorted(_id_set(params.get("keep_classes")) or []),
        "gt_keep_classes": sorted(_id_set(params.get("gt_keep_classes")) or []),
        "class_map": {int(k): int(v) for k, v in raw_map.items()},
        "class_agnostic": bool(params.get("class_agnostic", False)),
    }


def apply_class_policy(
    preds_per_image: dict[int, list[dict]],
    gts_per_image: dict[int, list[dict]],
    policy: dict[str, Any],
) -> tuple[dict[int, list[dict]], dict[int, list[dict]]]:
    """Вернуть новые словари предсказаний и разметки с применённой политикой классов."""
    keep = set(policy.get("keep_classes") or []) or None
    gt_keep = set(policy.get("gt_keep_classes") or []) or None
    cmap = policy.get("class_map") or {}
    agnostic = bool(policy.get("class_agnostic"))

    preds_out: dict[int, list[dict]] = {}
    for img, preds in preds_per_image.items():
        mapped = []
        for p in preds:
            cid = int(p.get("class_id", 0))
            if keep is not None and cid not in keep:
                continue
            mapped.append({**p, "class_id": 0 if agnostic else int(cmap.get(cid, cid))})
        preds_out[img] = mapped

    gts_out: dict[int, list[dict]] = {}
    for img, gts in gts_per_image.items():
        kept = []
        for g in gts:
            cid = int(g.get("class_id", 0))
            if gt_keep is not None and cid not in gt_keep:
                continue
            kept.append({**g, "class_id": 0 if agnostic else cid})
        gts_out[img] = kept
    return preds_out, gts_out


def filter_by_score(preds_per_image: dict[int, list[dict]], threshold: float) -> dict[int, list[dict]]:
    """Предсказания с уверенностью не ниже рабочего порога (для подсчёта и P/R)."""
    return {
        img: [p for p in preds if float(p.get("score", 0.0)) >= threshold]
        for img, preds in preds_per_image.items()
    }
