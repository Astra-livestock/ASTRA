"""
Реестр моделей CV: сборка ONNX/TorchScript-бэкендов детекции и оценки
состояния (рантаймы подменены), их ошибки и жадный NMS.
"""
import contextlib
import sys
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest

from apps.cv.pipelines import registry
from apps.cv.pipelines.counting import Detection
from apps.cv.tests.test_onnx_backend import FakeSession

RGB = np.zeros((20, 40, 3), dtype=np.uint8)


def mv(framework, weights="models/m.bin", config=None):
    return SimpleNamespace(id="mv-1", framework=framework, weights_path=weights, config_json=config)


class Tensor:
    def __init__(self, arr):
        self.arr = np.asarray(arr)

    def unsqueeze(self, dim):
        return Tensor(self.arr[None])

    def detach(self):
        return self

    def cpu(self):
        return self

    def numpy(self):
        return self.arr


def fake_torch(module=None, load_error=None):
    def load(buf, map_location):
        if load_error:
            raise load_error
        return module

    return SimpleNamespace(from_numpy=Tensor, no_grad=contextlib.nullcontext, jit=SimpleNamespace(load=load))


def fake_ort(session=None, error=None):
    def make(weights, providers):
        if error:
            raise error
        return session

    return SimpleNamespace(InferenceSession=make)


def ort_session(output):
    s = FakeSession(output)
    s.get_inputs = lambda: [SimpleNamespace(name="images")]
    return s


@contextlib.contextmanager
def runtimes(ort=None, torch=None, weights=b"w"):
    mods = {"onnxruntime": ort, "torch": torch}
    with mock.patch.object(registry, "_try_import", side_effect=lambda name: mods.get(name)), \
            mock.patch.object(registry, "_load_weights_bytes", return_value=weights), \
            mock.patch.dict(sys.modules, {"torch": torch} if torch else {}):
        yield


class TestHelpers:
    def test_settings_default_fallback(self):
        with mock.patch.dict(sys.modules, {"django.conf": None}):
            assert registry._settings_default("X", 7) == 7

    def test_try_import(self):
        assert registry._try_import("json") is not None
        assert registry._try_import("no_such_module_xyz") is None

    def test_load_weights(self, settings, tmp_path):
        settings.MEDIA_ROOT = str(tmp_path)
        assert registry._load_weights_bytes("") is None
        assert registry._load_weights_bytes("models/missing.onnx") is None
        (tmp_path / "models").mkdir()
        (tmp_path / "models" / "m.onnx").write_bytes(b"abc")
        assert registry._load_weights_bytes("models/m.onnx") == b"abc"

    def test_base_classes(self):
        with pytest.raises(NotImplementedError):
            registry._BaseDetectionBackend().detect(RGB)
        with pytest.raises(NotImplementedError):
            registry._BaseHealthScoringBackend().score()

    def test_nms(self):
        assert registry._greedy_nms([], 0.5) == []
        a = Detection(bbox=(0, 0, 10, 10), score=0.9)
        b = Detection(bbox=(1, 1, 10, 10), score=0.8)
        c = Detection(bbox=(0, 0, 10, 10), score=0.7, class_id=1)
        zero = Detection(bbox=(5, 5, 5, 5), score=0.6)
        assert registry._greedy_nms([b, a, c, zero], 0.5) == [a, c, zero]


class TestOnnxDetection:
    def test_none_frame_and_empty_output(self):
        backend = registry.OnnxDetectionBackend(FakeSession([]), "images", {"input_size": 32})
        assert backend.detect(None) == []
        backend.session.run = lambda *a: []
        assert backend.detect(RGB) == []

    def test_normalization_and_degenerate_boxes(self):
        out = np.array([[10, 10, 10, 20, 0.9, 0], [0, 0, 1], [8, 12, 24, 20, 0.9, 0]], dtype=object)
        session = FakeSession(np.array([list(r) for r in out[[0, 2]]], dtype=np.float32))
        backend = registry.OnnxDetectionBackend(session, "images", {
            "input_size": 32, "mean": [0.5] * 3, "std": [0.5] * 3, "apply_nms": False})
        dets = backend.detect(RGB)
        assert len(dets) == 1
        assert session.inputs[0].min() == pytest.approx(-1.0)
        assert registry.OnnxDetectionBackend._decode_xyxy([[1, 2, 3]]) == []

    def test_yolo_orientation_and_too_narrow(self):
        backend = registry.OnnxDetectionBackend(FakeSession(None), "i", {"output_format": "yolo"})
        assert backend._decode_yolo(np.zeros((3, 4))) == []
        raw = np.zeros((5, 6), dtype=np.float32)  # [4 + 1 класс, 6 якорей] без class_names
        raw[:, 0] = [16, 16, 8, 8, 0.9]
        rows = backend._decode_yolo(raw)
        assert rows[0][:4] == (12.0, 12.0, 20.0, 20.0)
        assert backend._decode_yolo(raw, score_threshold=0.95) == []

    def test_max_det_caps_boxes_with_and_without_nms(self):
        rows = np.array([[i * 6, 0, i * 6 + 5, 10, 0.5 + i / 100, 0] for i in range(5)], dtype=np.float32)
        for apply_nms in (True, False):
            backend = registry.OnnxDetectionBackend(FakeSession(rows), "i", {
                "input_size": 32, "max_det": 2, "apply_nms": apply_nms, "score_threshold": 0.1})
            dets = backend.detect(RGB)
            assert len(dets) == 2 and dets[0].score >= dets[1].score

    def test_xyxy_rows_below_threshold_are_dropped(self):
        rows = np.array([[0, 0, 10, 10, 0.9, 0], [12, 0, 22, 10, 0.05, 0]], dtype=np.float32)
        backend = registry.OnnxDetectionBackend(FakeSession(rows), "i", {"input_size": 32, "score_threshold": 0.25})
        dets = backend.detect(RGB)
        assert [d.score for d in dets] == [pytest.approx(0.9)]


class TestBuildInference:
    def test_none_and_heuristic_and_unknown(self):
        assert registry.build_inference_backend(None) is None
        assert registry.build_inference_backend(mv("heuristic")) is None
        assert registry.build_inference_backend(mv("tensorrt")) is None

    def test_onnx(self):
        with runtimes(ort=None):
            assert registry.build_inference_backend(mv("onnx")) is None
        with runtimes(ort=fake_ort(ort_session([])), weights=None):
            assert registry.build_inference_backend(mv("onnx")) is None
        with runtimes(ort=fake_ort(error=RuntimeError("bad model"))):
            assert registry.build_inference_backend(mv("onnx")) is None
        with runtimes(ort=fake_ort(ort_session([]))):
            backend = registry.build_inference_backend(mv("onnx", config={"input_size": 32}))
        assert backend.input_name == "images"

    def test_torch(self):
        with runtimes(torch=None):
            assert registry.build_inference_backend(mv("torch")) is None
        with runtimes(torch=fake_torch(), weights=None):
            assert registry.build_inference_backend(mv("torch")) is None
        with runtimes(torch=fake_torch(load_error=RuntimeError("bad pt"))):
            assert registry.build_inference_backend(mv("pytorch")) is None
        module = lambda x: (Tensor([[1, 2, 10, 12, 0.9, 0], [1, 2, 3, 4, 0.1, 0]]),)  # noqa: E731
        with runtimes(torch=fake_torch(module)):
            backend = registry.build_inference_backend(mv("torchscript"))
            dets = backend.detect(RGB)
        assert [d.bbox for d in dets] == [(1, 2, 10, 12)]

    def test_torch_detect_plain_array_and_error(self):
        backend = registry._TorchScriptDetectionBackend(lambda x: np.array([[1, 1, 5, 5, 0.5, 2]]), {})
        short = registry._TorchScriptDetectionBackend(lambda x: np.array([[1, 1, 5, 5, 0.5]]), {})
        with mock.patch.dict(sys.modules, {"torch": fake_torch()}):
            assert backend.detect(RGB)[0].class_id == 2
            assert short.detect(RGB) == []
            assert backend.detect(None) == []


class TestHealthBackends:
    def test_build(self):
        assert registry.build_health_scoring_backend(None) is None
        assert registry.build_health_scoring_backend(mv("onnx", weights="")) is None
        assert registry.build_health_scoring_backend(mv("heuristic")) is None
        with runtimes(ort=None, torch=None):
            assert registry.build_health_scoring_backend(mv("onnx")) is None
            assert registry.build_health_scoring_backend(mv("torch")) is None
        with runtimes(ort=fake_ort(ort_session([])), torch=fake_torch(), weights=None):
            assert registry.build_health_scoring_backend(mv("onnx")) is None
            assert registry.build_health_scoring_backend(mv("torch")) is None
        with runtimes(ort=fake_ort(error=RuntimeError("x")), torch=fake_torch(load_error=RuntimeError("y"))):
            assert registry.build_health_scoring_backend(mv("onnx")) is None
            assert registry.build_health_scoring_backend(mv("torch")) is None
        with runtimes(ort=fake_ort(ort_session([])), torch=fake_torch(lambda x: x)):
            assert isinstance(registry.build_health_scoring_backend(mv("onnx")), registry._OnnxHealthBackend)
            assert isinstance(registry.build_health_scoring_backend(mv("torch")), registry._TorchHealthBackend)

    def test_onnx_scores(self):
        softmax = registry._OnnxHealthBackend(ort_session(np.array([[0, 0, 5, 0, 0]], dtype=np.float32)),
                                              {"input_size": 16})
        assert softmax.score(rgb=None)["confidence"] == 0.0
        result = softmax.score(rgb=RGB)
        assert result["score"] == 3 and result["confidence"] > 0.9
        regression = registry._OnnxHealthBackend(ort_session(np.array([[9.0]], dtype=np.float32)), {})
        assert regression.score(rgb=RGB)["score"] == 5

    def test_torch_scores(self):
        with mock.patch.dict(sys.modules, {"torch": fake_torch()}):
            softmax = registry._TorchHealthBackend(lambda x: Tensor([[5, 0, 0, 0, 0]]), {})
            assert softmax.score(rgb=None)["confidence"] == 0.0
            assert softmax.score(rgb=RGB)["score"] == 1
            regression = registry._TorchHealthBackend(lambda x: [[0.2]], {})
            assert regression.score(rgb=RGB)["score"] == 1
            broken = registry._TorchHealthBackend(mock.Mock(side_effect=RuntimeError("cuda")), {})
            assert broken.score(rgb=RGB)["explanation"] == "Ошибка модели."
