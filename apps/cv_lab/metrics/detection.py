"""Метрики детекции: Precision/Recall/F1, mAP, PR-curve, ROC, confusion matrix.

Использует индустриальный стек:
  - torchmetrics.detection.MeanAveragePrecision — COCO-style mAP@0.5 и mAP@[.5:.95]
    (де-факто стандарт object detection).
  - sklearn.metrics — для PR-curve, ROC, average_precision.
  - supervision.detection.utils.box_iou_batch — vectorized IoU.

Выходные структуры — готовые data_json для plotly.js (тип LabMetricSnapshot.data_json).
"""
from __future__ import annotations

import logging
from typing import Any

import numpy as np
from django.utils.translation import gettext

logger = logging.getLogger(__name__)


def _to_tensor(arr):
    """Конвертация numpy → torch.Tensor (импортируется лениво, чтобы не тянуть torch
    при загрузке модуля; модуль может загружаться в worker без torch если кто-то
    случайно подключит metrics.* без runner.* — оно деградирует.)"""
    import torch

    return torch.as_tensor(arr)


def _bboxes_from_predictions(preds: list[dict]) -> np.ndarray:
    """Список dict → ndarray (N,4) в формате [x1,y1,x2,y2]."""
    if not preds:
        return np.zeros((0, 4), dtype=np.float32)
    out = np.zeros((len(preds), 4), dtype=np.float32)
    for i, p in enumerate(preds):
        box = (p.get("bbox_json") or {}).get("abs") or [0, 0, 0, 0]
        out[i, :] = box[:4]
    return out


def _scores_from_predictions(preds: list[dict]) -> np.ndarray:
    return np.array([float(p.get("score", 0.0)) for p in preds], dtype=np.float32)


def _labels_from_predictions(preds: list[dict]) -> np.ndarray:
    return np.array([int(p.get("class_id", 0)) for p in preds], dtype=np.int64)


def _bboxes_from_annotations(anns: list[dict]) -> np.ndarray:
    if not anns:
        return np.zeros((0, 4), dtype=np.float32)
    out = np.zeros((len(anns), 4), dtype=np.float32)
    for i, a in enumerate(anns):
        box = (a.get("bbox_json") or {}).get("abs") or [0, 0, 0, 0]
        out[i, :] = box[:4]
    return out


def _labels_from_annotations(anns: list[dict]) -> np.ndarray:
    return np.array([int(a.get("class_id", 0)) for a in anns], dtype=np.int64)


def compute_map_via_torchmetrics(
    per_image_preds: list[dict],
    per_image_gts: list[dict],
) -> dict[str, Any]:
    """Расчёт mAP через torchmetrics.MeanAveragePrecision.

    per_image_preds: [{boxes: (N,4), scores: (N,), labels: (N,)}, ...]
    per_image_gts:   [{boxes: (M,4), labels: (M,)}, ...]

    Возвращает {map_50, map_50_95, map_per_class, mar_100}.
    """
    try:
        import torch
        from torchmetrics.detection import MeanAveragePrecision
    except ImportError:
        # Основной образ без PyTorch: тот же эталонный COCOeval напрямую
        return compute_map_pycocotools(per_image_preds, per_image_gts)

    metric = MeanAveragePrecision(
        box_format="xyxy",
        iou_type="bbox",
        iou_thresholds=[round(0.5 + 0.05 * i, 2) for i in range(10)],
        class_metrics=True,
    )
    preds = [
        {
            "boxes": torch.as_tensor(p["boxes"], dtype=torch.float32),
            "scores": torch.as_tensor(p["scores"], dtype=torch.float32),
            "labels": torch.as_tensor(p["labels"], dtype=torch.long),
        }
        for p in per_image_preds
    ]
    targets = [
        {
            "boxes": torch.as_tensor(g["boxes"], dtype=torch.float32),
            "labels": torch.as_tensor(g["labels"], dtype=torch.long),
        }
        for g in per_image_gts
    ]
    metric.update(preds, targets)
    out = metric.compute()

    def _scalar(t):
        v = t.item() if hasattr(t, "item") else float(t)
        if np.isnan(v) or np.isinf(v):
            return None
        return float(v)

    map_per_class = []
    if "map_per_class" in out and out["map_per_class"] is not None:
        per_cls_raw = out["map_per_class"].cpu().numpy().tolist()
        # При class_metrics=True torchmetrics возвращает скаляр для одного класса
        # и список для нескольких — нормализуем в список.
        if isinstance(per_cls_raw, int | float):
            per_cls_raw = [per_cls_raw]
        for i, v in enumerate(per_cls_raw):
            if v is not None and not np.isnan(v):
                map_per_class.append({"class_id": i, "map": float(v)})

    return {
        "available": True,
        "backend": "torchmetrics",
        "map_50": _scalar(out.get("map_50", torch.tensor(float("nan")))),
        "map_50_95": _scalar(out.get("map", torch.tensor(float("nan")))),
        "map_75": _scalar(out.get("map_75", torch.tensor(float("nan")))),
        "mar_100": _scalar(out.get("mar_100", torch.tensor(float("nan")))),
        "map_per_class": map_per_class,
    }


def compute_map_pycocotools(per_image_preds: list[dict], per_image_gts: list[dict]) -> dict[str, Any]:
    """mAP (bbox) эталонным COCOeval из pycocotools — без PyTorch.

    Эталонная реализация методики COCO. Нужна основному образу, где PyTorch
    не установлен; формат входа и ключи результата — как у
    compute_map_via_torchmetrics. (torchmetrics при сверке на случайных
    наборах расходился с COCOeval до 0,05 по mAP@0.5 — эталоном считается
    COCOeval.)
    """
    try:
        from pycocotools.coco import COCO
        from pycocotools.cocoeval import COCOeval
    except ImportError as exc:
        logger.warning("pycocotools недоступен: %s", exc)
        return {"available": False, "backend": "none", "reason": str(exc)}
    import contextlib
    import io

    images: list[dict] = []
    annotations: list[dict] = []
    detections: list[dict] = []
    categories: set[int] = set()
    for img_id, (pred, gt) in enumerate(zip(per_image_preds, per_image_gts, strict=True), start=1):
        images.append({"id": img_id})
        for box, label in zip(np.asarray(gt["boxes"], dtype=float).reshape(-1, 4),
                              np.asarray(gt["labels"]).reshape(-1), strict=True):
            w, h = max(0.0, box[2] - box[0]), max(0.0, box[3] - box[1])
            categories.add(int(label))
            annotations.append({"id": len(annotations) + 1, "image_id": img_id, "category_id": int(label),
                                "bbox": [float(box[0]), float(box[1]), w, h], "area": w * h, "iscrowd": 0})
        for box, score, label in zip(np.asarray(pred["boxes"], dtype=float).reshape(-1, 4),
                                     np.asarray(pred["scores"], dtype=float).reshape(-1),
                                     np.asarray(pred["labels"]).reshape(-1), strict=True):
            categories.add(int(label))
            detections.append({"image_id": img_id, "category_id": int(label), "score": float(score),
                               "bbox": [float(box[0]), float(box[1]), max(0.0, box[2] - box[0]),
                                        max(0.0, box[3] - box[1])]})
    if not annotations:
        return {"available": False, "backend": "pycocotools", "reason": gettext("нет разметки для оценки")}

    with contextlib.redirect_stdout(io.StringIO()):  # COCOeval печатает сводку в stdout
        coco_gt = COCO()
        coco_gt.dataset = {"info": {}, "licenses": [], "images": images, "annotations": annotations,
                           "categories": [{"id": c} for c in sorted(categories)]}
        coco_gt.createIndex()
        coco_dt = coco_gt.loadRes(detections) if detections else COCO()
        if not detections:
            coco_dt.dataset = {"info": {}, "licenses": [], "images": images, "annotations": [],
                               "categories": coco_gt.dataset["categories"]}
            coco_dt.createIndex()
        evaluator = COCOeval(coco_gt, coco_dt, iouType="bbox")
        evaluator.evaluate()
        evaluator.accumulate()
        evaluator.summarize()

    def _stat(i: int) -> float | None:
        v = float(evaluator.stats[i])
        return None if v < 0 else v

    # precision: [IoU, recall, class, area, maxDets]; area=all, maxDets=100
    precision = evaluator.eval["precision"][:, :, :, 0, -1]
    per_class = []
    for k, cat_id in enumerate(evaluator.params.catIds):
        pc = precision[:, :, k]
        valid = pc[pc > -1]
        if valid.size:
            per_class.append({"class_id": int(cat_id), "map": float(valid.mean())})
    return {
        "available": True,
        "backend": "pycocotools",
        "map_50_95": _stat(0),
        "map_50": _stat(1),
        "map_75": _stat(2),
        "mar_100": _stat(8),
        "map_per_class": per_class,
    }


def compute_pr_curve(
    pred_scores: np.ndarray,
    pred_matches: np.ndarray,
    n_gt: int,
) -> dict[str, Any]:
    """PR-curve по детекциям, отсортированным по убыванию confidence.

    pred_scores: confidence каждой детекции (np.ndarray, dtype=float).
    pred_matches: 1 если детекция TP (имеет соответствующую GT с IoU >= threshold), иначе 0.
    n_gt: общее число GT-bbox.

    Используется sklearn.metrics.precision_recall_curve для строгого расчёта.
    """
    from sklearn.metrics import average_precision_score, precision_recall_curve

    if len(pred_scores) == 0 or n_gt == 0:
        return {"available": False, "reason": "empty predictions or ground truth"}

    # sklearn нужны бинарные метки. У нас pred_matches уже это (TP=1, FP=0).
    # Но n_gt — это общее число положительных классов; для precision_recall_curve
    # это эквивалент y_true (1 — это GT, 0 — FP). Однако в детекции FN
    # (пропущенные GT) формально не имеют score, поэтому добавляем виртуальные
    # «score=0» точки чтобы recall достигал максимума.
    n_fn = max(0, n_gt - int(pred_matches.sum()))
    y_true = np.concatenate([pred_matches.astype(int), np.ones(n_fn, dtype=int)])
    scores_extended = np.concatenate([pred_scores, np.zeros(n_fn, dtype=float)])

    p, r, thresholds = precision_recall_curve(y_true, scores_extended)
    ap = average_precision_score(y_true, scores_extended)

    # Удалим стартовую точку (sklearn добавляет precision=1, recall=0).
    return {
        "available": True,
        "precision": p.tolist(),
        "recall": r.tolist(),
        "thresholds": thresholds.tolist(),
        "average_precision": float(ap),
    }


def compute_roc_curve(pred_scores: np.ndarray, pred_matches: np.ndarray, n_gt: int) -> dict[str, Any]:
    """ROC по детекциям (TP-rate vs FP-rate)."""
    from sklearn.metrics import roc_auc_score, roc_curve

    if len(pred_scores) == 0:
        return {"available": False, "reason": "empty predictions"}

    n_fn = max(0, n_gt - int(pred_matches.sum()))
    y_true = np.concatenate([pred_matches.astype(int), np.ones(n_fn, dtype=int)])
    scores_extended = np.concatenate([pred_scores, np.zeros(n_fn, dtype=float)])

    try:
        fpr, tpr, thresholds = roc_curve(y_true, scores_extended)
        auc = roc_auc_score(y_true, scores_extended)
    except ValueError as exc:
        return {"available": False, "reason": str(exc)}

    return {
        "available": True,
        "fpr": fpr.tolist(),
        "tpr": tpr.tolist(),
        "thresholds": thresholds.tolist(),
        "auc": float(auc),
    }


def compute_confusion_matrix(
    pred_labels: np.ndarray,
    pred_matches: np.ndarray,
    pred_match_target_label: np.ndarray,
    n_classes: int,
) -> dict[str, Any]:
    """Confusion matrix по детекциям.

    Считаем по TP: «модель сказала класс X, на самом деле было Y». FP отдельно
    в столбец 'background'.
    """
    matrix = np.zeros((n_classes + 1, n_classes + 1), dtype=int)
    for pred_label, is_match, target_label in zip(pred_labels, pred_matches, pred_match_target_label, strict=False):
        pl = int(pred_label) if 0 <= int(pred_label) < n_classes else n_classes
        if is_match:
            tl = int(target_label) if 0 <= int(target_label) < n_classes else n_classes
            matrix[tl, pl] += 1
        else:
            # FP — нет GT (background row)
            matrix[n_classes, pl] += 1
    return {
        "matrix": matrix.tolist(),
        "n_classes": n_classes,
        "extra_label": "background",
    }


def _box_iou(boxes_a: np.ndarray, boxes_b: np.ndarray) -> np.ndarray:
    """Vectorized IoU. boxes — (N, 4) в формате [x1,y1,x2,y2]."""
    if len(boxes_a) == 0 or len(boxes_b) == 0:
        return np.zeros((len(boxes_a), len(boxes_b)), dtype=np.float32)
    try:
        from supervision.detection.utils import box_iou_batch

        return box_iou_batch(boxes_a, boxes_b)
    except Exception:  # noqa: BLE001
        # Fallback на numpy
        xa1, ya1, xa2, ya2 = np.split(boxes_a, 4, axis=1)
        xb1, yb1, xb2, yb2 = np.split(boxes_b, 4, axis=1)
        inter_x1 = np.maximum(xa1, xb1.T)
        inter_y1 = np.maximum(ya1, yb1.T)
        inter_x2 = np.minimum(xa2, xb2.T)
        inter_y2 = np.minimum(ya2, yb2.T)
        inter_w = np.clip(inter_x2 - inter_x1, 0, None)
        inter_h = np.clip(inter_y2 - inter_y1, 0, None)
        inter = inter_w * inter_h
        area_a = (xa2 - xa1) * (ya2 - ya1)
        area_b = (xb2 - xb1) * (yb2 - yb1)
        union = area_a + area_b.T - inter
        return np.where(union > 0, inter / union, 0).astype(np.float32)


def match_predictions_to_ground_truth(
    preds_per_image: dict[int, list[dict]],
    gts_per_image: dict[int, list[dict]],
    iou_threshold: float = 0.5,
) -> dict[str, Any]:
    """Greedy matching детекций к GT.

    Возвращает агрегированный набор: scores, matches, pred_labels, target_labels —
    для последующих PR/ROC/confusion matrix.
    """
    all_scores: list[float] = []
    all_matches: list[int] = []
    all_pred_labels: list[int] = []
    all_target_labels: list[int] = []
    total_gt = 0

    for image_id in set(list(preds_per_image.keys()) + list(gts_per_image.keys())):
        preds = preds_per_image.get(image_id, [])
        gts = gts_per_image.get(image_id, [])
        total_gt += len(gts)

        # Сортируем предсказания по убыванию confidence.
        preds_sorted = sorted(preds, key=lambda p: -float(p.get("score", 0.0)))

        pred_boxes = _bboxes_from_predictions(preds_sorted)
        gt_boxes = _bboxes_from_annotations(gts)
        iou_matrix = _box_iou(pred_boxes, gt_boxes) if len(pred_boxes) > 0 and len(gt_boxes) > 0 else None

        gt_taken = set()
        for i, p in enumerate(preds_sorted):
            score = float(p.get("score", 0.0))
            pred_label = int(p.get("class_id", 0))
            all_scores.append(score)
            all_pred_labels.append(pred_label)

            if iou_matrix is None:
                all_matches.append(0)
                all_target_labels.append(-1)
                continue

            best_iou = 0.0
            best_j = -1
            for j in range(len(gts)):
                if j in gt_taken:
                    continue
                if iou_matrix[i, j] >= iou_threshold and iou_matrix[i, j] > best_iou:
                    # Доп. требование: класс совпадает
                    if int(gts[j].get("class_id", 0)) == pred_label:
                        best_iou = float(iou_matrix[i, j])
                        best_j = j

            if best_j >= 0:
                gt_taken.add(best_j)
                all_matches.append(1)
                all_target_labels.append(int(gts[best_j].get("class_id", 0)))
            else:
                all_matches.append(0)
                all_target_labels.append(-1)

    return {
        "scores": np.array(all_scores, dtype=np.float32),
        "matches": np.array(all_matches, dtype=np.int32),
        "pred_labels": np.array(all_pred_labels, dtype=np.int32),
        "target_labels": np.array(all_target_labels, dtype=np.int32),
        "total_gt": total_gt,
    }


def compute_detection_metrics(
    preds_per_image: dict[int, list[dict]],
    gts_per_image: dict[int, list[dict]],
    classes: list[dict],
    iou_threshold: float = 0.5,
) -> dict[str, Any]:
    """Полный набор метрик детекции для LabMetricSnapshot.data_json.

    preds_per_image: {image_id: [{bbox_json, score, class_id}, ...]}
    gts_per_image:   {image_id: [{bbox_json, class_id}, ...]}
    classes: список [{id, name}, ...]
    """
    n_classes = max(1, len(classes))

    # 1. Matching + PR/ROC/CM
    matched = match_predictions_to_ground_truth(
        preds_per_image, gts_per_image, iou_threshold=iou_threshold
    )
    pr = compute_pr_curve(matched["scores"], matched["matches"], matched["total_gt"])
    roc = compute_roc_curve(matched["scores"], matched["matches"], matched["total_gt"])
    cm = compute_confusion_matrix(
        matched["pred_labels"], matched["matches"], matched["target_labels"], n_classes
    )

    # 2. mAP через torchmetrics: подготовим формат
    image_ids = sorted(set(list(preds_per_image.keys()) + list(gts_per_image.keys())))
    per_img_preds = []
    per_img_gts = []
    for image_id in image_ids:
        preds = preds_per_image.get(image_id, [])
        gts = gts_per_image.get(image_id, [])
        per_img_preds.append(
            {
                "boxes": _bboxes_from_predictions(preds),
                "scores": _scores_from_predictions(preds),
                "labels": _labels_from_predictions(preds),
            }
        )
        per_img_gts.append(
            {
                "boxes": _bboxes_from_annotations(gts),
                "labels": _labels_from_annotations(gts),
            }
        )
    map_metrics = compute_map_via_torchmetrics(per_img_preds, per_img_gts)

    # 3. Итоговые скалярные метрики (на уровне выбранного IoU threshold)
    n_tp = int(matched["matches"].sum())
    n_fp = int((1 - matched["matches"]).sum())
    n_fn = max(0, matched["total_gt"] - n_tp)
    precision = n_tp / max(1, n_tp + n_fp)
    recall = n_tp / max(1, n_tp + n_fn)
    f1 = 2 * precision * recall / max(1e-9, precision + recall)

    return {
        "iou_threshold": iou_threshold,
        "n_predictions": int(len(matched["scores"])),
        "n_ground_truth": int(matched["total_gt"]),
        "tp": n_tp,
        "fp": n_fp,
        "fn": n_fn,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "map": map_metrics,
        "pr_curve": pr,
        "roc_curve": roc,
        "confusion_matrix": cm,
        "classes": classes,
    }
