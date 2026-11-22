"""
ONNX-детектор (apps.cv.pipelines.registry.OnnxDetectionBackend).

Сессия ONNX Runtime подменяется: проверяются разбор выходов (xyxy и формат
экспорта Ultralytics YOLO) и обратный пересчёт координат после letterbox —
раньше поля и пропорции не учитывались, и на неквадратных кадрах рамки
смещались.
"""
import numpy as np
import pytest

from apps.cv.pipelines.registry import OnnxDetectionBackend


class FakeSession:
    def __init__(self, output):
        self.output = output
        self.inputs = []

    def run(self, _names, feeds):
        self.inputs.append(next(iter(feeds.values())))
        return [self.output]


def _frame(w=640, h=320):
    return np.zeros((h, w, 3), dtype=np.uint8)


def test_xyxy_output_maps_back_through_letterbox():
    # Кадр 640×320 вписан в 320×320: масштаб 0.5, поля по 80 пикселей сверху и снизу.
    out = np.array([[[50, 100, 150, 140, 0.9, 0]]], dtype=np.float32)
    backend = OnnxDetectionBackend(FakeSession(out), "images", {"input_size": 320, "class_names": {"0": "sheep"}})
    (det,) = backend.detect(_frame())
    assert det.bbox == (100, 40, 300, 120)
    assert (det.class_name, round(det.score, 2)) == ("sheep", 0.9)


def test_yolo_export_format_decoded_and_filtered():
    # Ultralytics: [1, 4 + nc, N]; два класса, три якоря; NMS снаружи модели
    raw = np.zeros((1, 6, 3), dtype=np.float32)
    raw[0, :, 0] = [100, 160, 40, 40, 0.10, 0.85]   # класс 1 (cow) — принят
    raw[0, :, 1] = [101, 161, 40, 40, 0.10, 0.80]   # дубль — убирает NMS
    raw[0, :, 2] = [200, 200, 20, 20, 0.05, 0.10]   # ниже порога
    backend = OnnxDetectionBackend(
        FakeSession(raw), "images",
        {"output_format": "yolo", "input_size": 320, "class_names": {"0": "sheep", "1": "cow"}},
    )
    dets = backend.detect(_frame())
    assert len(dets) == 1
    assert dets[0].class_name == "cow" and dets[0].score == pytest.approx(0.85)
    # cx=100 cy=160 w=h=40 во входе → (80..120, 140..180); минус поле 80, деление на 0.5
    assert dets[0].bbox == (160, 120, 240, 200)


def test_yolo_letterbox_pads_with_ultralytics_gray():
    session = FakeSession(np.zeros((1, 5, 1), dtype=np.float32))
    OnnxDetectionBackend(session, "images", {"output_format": "yolo", "input_size": 64}).detect(_frame(64, 32))
    tensor = session.inputs[0]
    assert tensor.shape == (1, 3, 64, 64)
    assert tensor[0, 0, 0, 0] == pytest.approx(114 / 255)  # поле, а не чёрный


def test_yolo_end2end_rows_kept_without_nms_and_gray_padding():
    # YOLOv10 / YOLO26 без NMS: [1, max_det, 6] — x1, y1, x2, y2, score, class во входе модели.
    # Две сильно перекрытые рамки остаются обе: дублей такая голова не выдаёт, NMS не нужен.
    out = np.zeros((1, 4, 6), dtype=np.float32)
    out[0, 0] = [80, 140, 120, 180, 0.90, 0]
    out[0, 1] = [82, 141, 121, 181, 0.70, 0]
    out[0, 2] = [10, 90, 20, 100, 0.10, 0]   # кандидат ниже порога 0,25 — отброшен
    session = FakeSession(out)
    backend = OnnxDetectionBackend(session, "images",
                                   {"output_format": "yolo_end2end", "input_size": 320, "class_names": {"0": "sheep"}})
    dets = backend.detect(_frame())
    assert [d.bbox for d in dets] == [(160, 120, 240, 200), (164, 122, 242, 202)]
    assert session.inputs[0][0, 0, 0, 0] == pytest.approx(114 / 255)


def test_yolo_end2end_nms_can_be_forced():
    out = np.array([[[80, 140, 120, 180, 0.9, 0], [82, 141, 121, 181, 0.7, 0]]], dtype=np.float32)
    backend = OnnxDetectionBackend(FakeSession(out), "images",
                                   {"output_format": "yolo_end2end", "input_size": 320, "apply_nms": True})
    assert len(backend.detect(_frame())) == 1


def test_class_names_list_and_unknown_id():
    out = np.array([[[0, 0, 10, 10, 0.9, 3]]], dtype=np.float32)
    backend = OnnxDetectionBackend(FakeSession(out), "images",
                                   {"input_size": 64, "class_names": ["sheep"], "apply_nms": False})
    (det,) = backend.detect(_frame(64, 64))
    assert det.class_name == "animal"


def test_runtime_error_returns_no_detections():
    class Broken:
        def run(self, *_a):
            raise RuntimeError("bad model")

    assert OnnxDetectionBackend(Broken(), "images", {}).detect(_frame()) == []
