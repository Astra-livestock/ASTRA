"""
Model Registry: фабрики backend-объектов для обученных моделей.

Поддерживаемые framework:
    - heuristic         → встроенный baseline (без зависимостей).
    - onnx              → onnxruntime (опционально установлен).
    - torch / pytorch   → torch.jit.load для TorchScript .pt.
    - tensorrt          → требует tensorrt + cuda (camera-agent / edge).
    - openvino          → opencv-python с DNN, опционально.

Подключение реальных весов:
    1. Положить файл в storage (media/models/...).
    2. Создать ModelVersion(weights_path='models/...', framework='onnx',
       task='detection'|'health_scoring', status='validated').
    3. Backend будет автоматически использоваться.

Если backend не загружается — функции возвращают None, и пайплайн
автоматически переключается на baseline.
"""
from __future__ import annotations

import logging
from typing import Any

from django.utils.translation import gettext

logger = logging.getLogger(__name__)


def _settings_default(name: str, fallback):
    """Безопасно вернуть Django setting; вернуть fallback если settings недоступен."""
    try:
        from django.conf import settings
        return getattr(settings, name, fallback)
    except Exception:
        return fallback


# ---------------------------------------------------------------------------
# Loader helpers
# ---------------------------------------------------------------------------
def _try_import(module_name: str):
    try:
        return __import__(module_name)
    except Exception:
        return None


def _load_weights_bytes(weights_path: str) -> bytes | None:
    if not weights_path:
        return None
    try:
        from apps.cameras import storage

        return storage.read_bytes(weights_path)
    except Exception as exc:
        logger.warning("Failed to read weights at %s: %s", weights_path, exc)
        return None


# ---------------------------------------------------------------------------
# Detection backends
# ---------------------------------------------------------------------------
class _BaseDetectionBackend:
    name = "base"

    def detect(self, rgb) -> list:
        raise NotImplementedError


class OnnxDetectionBackend(_BaseDetectionBackend):
    """
    Детектор на ONNX Runtime.

    Форматы выхода (ModelVersion.config_json["output_format"]):
      * "xyxy" (по умолчанию) — [N, 6]: x1, y1, x2, y2, score, class_id
        в координатах входа модели;
      * "yolo" — экспорт Ultralytics YOLOv5u/YOLOv8/YOLO11: [1, 4 + число классов, N]
        (cx, cy, w, h и оценки классов), без встроенного NMS;
      * "yolo_end2end" — экспорт Ultralytics без NMS (YOLOv10, YOLO26, end2end=True):
        [1, max_det, 6] — x1, y1, x2, y2, score, class_id. Повторяющихся рамок
        модель не выдаёт, NMS не применяется.

    Кадр вписывается в квадрат input_size с сохранением пропорций и полями
    (letterbox); координаты детекций пересчитываются обратно с учётом масштаба
    и полей — для неквадратных кадров это обязательно.
    """

    name = "onnx"
    YOLO_PAD_VALUE = 114  # цвет полей, с которым обучаются модели Ultralytics
    ULTRALYTICS_FORMATS = ("yolo", "yolo_end2end")

    def __init__(self, ort_session, input_name: str, config: dict[str, Any]):
        self.session = ort_session
        self.input_name = input_name
        self.config = dict(config or {})
        self.output_format = str(self.config.get("output_format") or "xyxy").lower()

    def _class_name(self, cls: int) -> str:
        names = self.config.get("class_names") or {}
        if isinstance(names, list):
            return str(names[cls]) if 0 <= cls < len(names) else "animal"
        # JSON хранит ключи строками; поддерживаем и целые
        return str(names.get(str(cls), names.get(cls, "animal")))

    def detect(self, rgb):
        import numpy as np

        if rgb is None:
            return []
        input_size = int(self.config.get("input_size") or _settings_default("CV_DEFAULT_INPUT_SIZE", 640))
        pad = self.YOLO_PAD_VALUE if self.output_format in self.ULTRALYTICS_FORMATS else 0
        img, scale, ox, oy = self._resize_letterbox(rgb, input_size, pad_value=pad)
        chw = img.astype("float32").transpose(2, 0, 1) / 255.0
        mean, std = self.config.get("mean"), self.config.get("std")
        if mean is not None and std is not None:
            chw = (chw - np.asarray(mean, dtype="float32").reshape(3, 1, 1)) / np.asarray(
                std, dtype="float32").reshape(3, 1, 1)
        try:
            outputs = self.session.run(None, {self.input_name: np.expand_dims(chw, axis=0)})
        except Exception as exc:
            logger.warning("ONNX detect failed: %s", exc)
            return []
        if not outputs:
            return []
        score_thr = float(self.config.get("score_threshold") or _settings_default("CV_DEFAULT_CONFIDENCE", 0.25))
        rows = (self._decode_yolo(outputs[0], score_thr) if self.output_format == "yolo"
                else self._decode_xyxy(outputs[0]))
        h, w = rgb.shape[:2]
        raw = []
        for x1, y1, x2, y2, score, cls in rows:
            if score < score_thr:
                continue
            # обратно из координат входа (с полями) в координаты исходного кадра
            bx1 = min(max((x1 - ox) / scale, 0.0), w - 1)
            by1 = min(max((y1 - oy) / scale, 0.0), h - 1)
            bx2 = min(max((x2 - ox) / scale, 0.0), w - 1)
            by2 = min(max((y2 - oy) / scale, 0.0), h - 1)
            if bx2 <= bx1 or by2 <= by1:
                continue
            raw.append(self._detection(bx1, by1, bx2, by2, score, int(cls)))
        # Не больше max_det рамок на кадр (как в Ultralytics, по умолчанию 300):
        # иначе на низком пороге оценки NMS разбирал бы тысячи кандидатов.
        max_det = int(self.config.get("max_det") or 300)
        if self.config.get("apply_nms", self.output_format != "yolo_end2end"):
            iou_thr = float(self.config.get("nms_iou") or _settings_default("CV_DEFAULT_IOU", 0.45))
            raw = sorted(raw, key=lambda d: d.score, reverse=True)[: max_det * 10]
            return _greedy_nms(raw, iou_thr)[:max_det]
        return sorted(raw, key=lambda d: d.score, reverse=True)[:max_det]

    def _detection(self, x1, y1, x2, y2, score, cls):
        from .counting import Detection

        return Detection(bbox=(int(round(x1)), int(round(y1)), int(round(x2)), int(round(y2))),
                         score=float(score), class_id=cls, class_name=self._class_name(cls))

    @staticmethod
    def _decode_xyxy(out) -> list[tuple]:
        import numpy as np

        arr = np.asarray(out)
        if arr.ndim == 3:
            arr = arr[0]
        return [tuple(float(v) for v in row[:6]) for row in arr if len(row) >= 6]

    def _decode_yolo(self, out, score_threshold: float = 0.0) -> list[tuple]:
        """Выход Ultralytics → строки (x1, y1, x2, y2, score, cls).

        Рамки ниже score_threshold отбрасываются векторно, до построения
        списка: на входе 1280 якорей ~33 600, и почти все они пустые.
        """
        import numpy as np

        arr = np.asarray(out, dtype="float32")
        if arr.ndim == 3:
            arr = arr[0]
        # Ultralytics отдаёт [4 + nc, N]; приводим к [N, 4 + nc]. Ориентация — по
        # числу классов модели, если оно известно, иначе по тому, что якорей больше.
        names = self.config.get("class_names") or {}
        width = 4 + len(names) if names else None
        if width is not None and arr.shape[0] == width and arr.shape[1] != width:
            arr = arr.T
        elif width is None and arr.shape[0] < arr.shape[1]:
            arr = arr.T
        if arr.shape[1] < 5:
            return []
        boxes, scores = arr[:, :4], arr[:, 4:]
        cls = scores.argmax(axis=1)
        conf = scores[np.arange(len(scores)), cls]
        keep = np.nonzero(conf >= score_threshold)[0]
        cx, cy, bw, bh = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
        return [
            (float(cx[i] - bw[i] / 2), float(cy[i] - bh[i] / 2), float(cx[i] + bw[i] / 2),
             float(cy[i] + bh[i] / 2), float(conf[i]), int(cls[i]))
            for i in keep
        ]

    @staticmethod
    def _resize_letterbox(rgb, size: int, pad_value: int = 0):
        """Вписать кадр в квадрат size×size. Возвращает (canvas, scale, offset_x, offset_y)."""
        import numpy as np
        from PIL import Image

        h, w = rgb.shape[:2]
        scale = size / max(h, w)
        nh, nw = max(1, round(h * scale)), max(1, round(w * scale))
        img = Image.fromarray(np.ascontiguousarray(rgb)).resize((nw, nh))
        canvas = np.full((size, size, 3), pad_value, dtype="uint8")
        ox, oy = (size - nw) // 2, (size - nh) // 2
        canvas[oy: oy + nh, ox: ox + nw] = np.asarray(img)[:, :, :3]
        return canvas, scale, ox, oy


def build_inference_backend(model_version):
    """Создать backend для детекции/трекинга. Возвращает None если backend недоступен."""
    if model_version is None:
        return None
    fw = (model_version.framework or "").lower()
    if fw == "heuristic":
        return None  # baseline сам по себе

    if fw == "onnx":
        ort = _try_import("onnxruntime")
        if ort is None:
            logger.warning("onnxruntime not installed; cannot load model_version=%s", model_version.id)
            return None
        weights = _load_weights_bytes(model_version.weights_path)
        if not weights:
            return None
        try:
            sess = ort.InferenceSession(weights, providers=["CPUExecutionProvider"])
            inp_name = sess.get_inputs()[0].name
            return OnnxDetectionBackend(sess, inp_name, model_version.config_json or {})
        except Exception as exc:
            logger.warning("ONNX session failed: %s", exc)
            return None

    if fw in ("torch", "pytorch", "torchscript"):
        torch = _try_import("torch")
        if torch is None:
            logger.warning("torch not installed; cannot load model_version=%s", model_version.id)
            return None
        weights = _load_weights_bytes(model_version.weights_path)
        if not weights:
            return None
        try:
            import io

            module = torch.jit.load(io.BytesIO(weights), map_location="cpu")
            return _TorchScriptDetectionBackend(module, model_version.config_json or {})
        except Exception as exc:
            logger.warning("TorchScript load failed: %s", exc)
            return None

    logger.info("Framework '%s' not supported by built-in registry. Provide custom backend.", fw)
    return None


class _TorchScriptDetectionBackend(_BaseDetectionBackend):
    name = "torchscript"

    def __init__(self, module, config: dict):
        self.module = module
        self.config = config

    def detect(self, rgb):
        from .counting import Detection

        try:
            import numpy as np
            import torch

            x = torch.from_numpy(rgb.astype("float32").transpose(2, 0, 1) / 255.0).unsqueeze(0)
            with torch.no_grad():
                out = self.module(x)
            if isinstance(out, list | tuple):
                out = out[0]
            if hasattr(out, "detach"):
                out = out.detach().cpu().numpy()
            else:
                out = np.asarray(out)
            detections = []
            for row in out:
                if len(row) < 6:
                    continue
                x1, y1, x2, y2, score, cls = row[:6]
                if float(score) < self.config.get("score_threshold", 0.2):
                    continue
                detections.append(Detection(
                    bbox=(int(x1), int(y1), int(x2), int(y2)),
                    score=float(score),
                    class_id=int(cls),
                ))
            return detections
        except Exception as exc:
            logger.warning("TorchScript detect failed: %s", exc)
            return []


# ---------------------------------------------------------------------------
# Health scoring backends
# ---------------------------------------------------------------------------
class _BaseHealthScoringBackend:
    def score(self, rgb=None, depth=None, points=None) -> dict:
        raise NotImplementedError


def build_health_scoring_backend(model_version):
    """
    Создать backend для health-scoring модели. None если недоступно.

    Реальный backend: ONNX/Torch с выходом softmax по 5 классам или регрессией.
    """
    if model_version is None or not model_version.weights_path:
        return None
    fw = (model_version.framework or "").lower()

    if fw == "onnx":
        ort = _try_import("onnxruntime")
        if ort is None:
            return None
        weights = _load_weights_bytes(model_version.weights_path)
        if not weights:
            return None
        try:
            sess = ort.InferenceSession(weights, providers=["CPUExecutionProvider"])
            return _OnnxHealthBackend(sess, model_version.config_json or {})
        except Exception as exc:
            logger.warning("ONNX health backend init failed: %s", exc)
            return None

    if fw in ("torch", "pytorch", "torchscript"):
        torch = _try_import("torch")
        if torch is None:
            return None
        weights = _load_weights_bytes(model_version.weights_path)
        if not weights:
            return None
        try:
            import io

            module = torch.jit.load(io.BytesIO(weights), map_location="cpu")
            return _TorchHealthBackend(module, model_version.config_json or {})
        except Exception as exc:
            logger.warning("Torch health backend init failed: %s", exc)
            return None

    return None


class _OnnxHealthBackend(_BaseHealthScoringBackend):
    def __init__(self, sess, config: dict):
        self.sess = sess
        self.config = config

    def score(self, rgb=None, depth=None, points=None) -> dict:
        import numpy as np

        if rgb is None:
            return {"score": 3, "confidence": 0.0, "explanation": gettext("Нет цветного снимка — модель не запускалась.")}
        input_size = int(self.config.get("input_size", 224))
        from PIL import Image

        img = np.asarray(Image.fromarray(rgb).resize((input_size, input_size)))
        chw = img.astype("float32").transpose(2, 0, 1) / 255.0
        inp = np.expand_dims(chw, axis=0)
        out = self.sess.run(None, {self.sess.get_inputs()[0].name: inp})[0]
        # Принимаем либо softmax(5) либо одно число (регрессия 1..5).
        if out.ndim == 2 and out.shape[1] == 5:
            probs = _softmax(out[0])
            score = int(np.argmax(probs)) + 1
            conf = float(np.max(probs))
        else:
            val = float(out.flatten()[0])
            score = int(round(max(1, min(5, val))))
            conf = 0.5
        return {
            "score": score,
            "confidence": conf,
            "explanation": gettext("Модель {name}: оценка {score}, уверенность {confidence}.").format(
                name=self.config.get("name", "onnx"), score=score, confidence=f"{conf:.2f}"),
            "evidence": [{"feature_code": "model_output", "feature_label": gettext("Выход модели"),
                          "value_numeric": float(score)}],
        }


class _TorchHealthBackend(_BaseHealthScoringBackend):
    def __init__(self, module, config: dict):
        self.module = module
        self.config = config

    def score(self, rgb=None, depth=None, points=None) -> dict:
        try:
            import numpy as np
            import torch

            if rgb is None:
                return {"score": 3, "confidence": 0.0, "explanation": gettext("Нет цветного снимка.")}
            x = torch.from_numpy(rgb.astype("float32").transpose(2, 0, 1) / 255.0).unsqueeze(0)
            with torch.no_grad():
                out = self.module(x)
            arr = out.detach().cpu().numpy() if hasattr(out, "detach") else np.asarray(out)
            if arr.ndim == 2 and arr.shape[1] == 5:
                probs = _softmax(arr[0])
                score = int(np.argmax(probs)) + 1
                conf = float(np.max(probs))
            else:
                val = float(arr.flatten()[0])
                score = int(round(max(1, min(5, val))))
                conf = 0.5
            return {
                "score": score,
                "confidence": conf,
                "explanation": gettext("Модель TorchScript: оценка {score}.").format(score=score),
                "evidence": [],
            }
        except Exception as exc:
            logger.warning("Torch health score failed: %s", exc)
            return {"score": 3, "confidence": 0.0, "explanation": gettext("Ошибка модели.")}


def _softmax(x):
    import numpy as np

    e = np.exp(x - x.max())
    return e / e.sum()


def _greedy_nms(detections: list, iou_threshold: float) -> list:
    """
    Greedy Non-Maximum Suppression: сортирует по score убыв., оставляет
    топ-N с IoU < threshold относительно уже выбранных.

    Применяется ко всем классам сразу — для МРС обычно один класс «sheep»;
    для multi-class моделей лучше делать отдельный NMS по класcу (см.
    Detection.class_id), но текущий API возвращает плоский список —
    эта функция consciously оставлена простой.
    """
    from .counting import Detection  # local: избежать циклического импорта
    if not detections:
        return []
    sorted_dets = sorted(detections, key=lambda d: d.score, reverse=True)
    kept: list[Detection] = []
    for det in sorted_dets:
        ok = True
        for k in kept:
            if k.class_id != det.class_id:
                continue
            # IoU вычислим инлайново — чтобы не зависеть от counting._iou
            ax1, ay1, ax2, ay2 = det.bbox
            bx1, by1, bx2, by2 = k.bbox
            ix1, iy1 = max(ax1, bx1), max(ay1, by1)
            ix2, iy2 = min(ax2, bx2), min(ay2, by2)
            iw, ih = max(0, ix2 - ix1), max(0, iy2 - iy1)
            inter = iw * ih
            area_a = max(0, ax2 - ax1) * max(0, ay2 - ay1)
            area_b = max(0, bx2 - bx1) * max(0, by2 - by1)
            union = area_a + area_b - inter
            iou = inter / union if union > 0 else 0.0
            if iou >= iou_threshold:
                ok = False
                break
        if ok:
            kept.append(det)
    return kept


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
__all__ = [
    "build_inference_backend",
    "build_health_scoring_backend",
]
