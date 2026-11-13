"""
Ветки офлайн-прогона лаборатории: адаптер Ultralytics, GPU через pynvml,
MLflow, пакетная запись предсказаний, сбои детектора и чтения кадров.
Внешние библиотеки подменены модулями-заглушками.
"""
import io
import sys
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest
from django.core.files.base import ContentFile
from PIL import Image

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cv.models import InferenceRun, UploadedVideo
from apps.cv.pipelines.counting import Detection
from apps.cv.tests.factories import ModelVersionFactory
from apps.cv_lab.models import LabAnnotation, LabDataset, LabDatasetItem, LabPrediction, LabRun, LabSession
from apps.cv_lab.services import runner

pytestmark = pytest.mark.django_db


def _png():
    buf = io.BytesIO()
    Image.fromarray(np.full((16, 16, 3), 100, dtype=np.uint8)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")


@pytest.fixture
def lab():
    tenant = TenantFactory()
    sess = LabSession.objects.create(tenant=tenant, name="r", created_by=UserFactory(tenant=tenant, role="admin"))
    ds = LabDataset.objects.create(lab_session=sess, name="d", classes_json=[{"id": 0, "name": "sheep"}])
    items = []
    for i in range(3):
        item = LabDatasetItem(dataset=ds, frame_index=i, width=16, height=16)
        item.image.save(f"f{i}.png", ContentFile(_png()), save=False)
        item.save()
        items.append(item)
    LabDatasetItem.objects.create(dataset=ds, frame_index=9, width=16, height=16)  # без изображения
    LabAnnotation.objects.create(item=items[0], class_id=0, class_name="sheep", bbox_json={"abs": [1, 1, 8, 8]})
    run = LabRun.objects.create(lab_session=sess, dataset=ds, model_version=ModelVersionFactory(),
                                kind=LabRun.Kind.OFFLINE_DATASET, params_json={"conf": 0.3, "skip": [1]})
    return SimpleNamespace(tenant=tenant, sess=sess, ds=ds, items=items, run=run)


def fake_pynvml(fail=False):
    def init():
        if fail:
            raise RuntimeError("no driver")

    return SimpleNamespace(
        nvmlInit=init, nvmlShutdown=mock.Mock(side_effect=RuntimeError("already down")),
        nvmlDeviceGetHandleByIndex=lambda i: "gpu0",
        nvmlDeviceGetUtilizationRates=lambda h: SimpleNamespace(gpu=42),
        nvmlDeviceGetMemoryInfo=lambda h: SimpleNamespace(used=512 * 1024 * 1024))


def fake_mlflow():
    return mock.Mock(start_run=mock.Mock(return_value=SimpleNamespace(info=SimpleNamespace(run_id="mlf-1"))))


class TestHelpers:
    def test_progress_cache_errors(self):
        with mock.patch.object(runner.cache, "set", side_effect=RuntimeError("redis")):
            runner.report_run_progress("r", pct=5, stage="x")
        with mock.patch.object(runner.cache, "get", side_effect=RuntimeError("redis")):
            assert runner.read_run_progress("r") is None

    def test_gpu_sample(self):
        with mock.patch.dict(sys.modules, {"pynvml": fake_pynvml()}):
            assert runner._gpu_sample() == (42.0, 512.0)
        with mock.patch.dict(sys.modules, {"pynvml": fake_pynvml(fail=True)}):
            assert runner._gpu_sample() == (None, None)

    def test_load_image_failure(self, lab):
        bare = LabDatasetItem.objects.get(dataset=lab.ds, frame_index=9)
        assert runner._load_image_rgb(bare) is None
        with mock.patch("PIL.Image.open", side_effect=OSError("truncated")):
            assert runner._load_image_rgb(lab.items[0]) is None


class TestUltralytics:
    def _model(self, results):
        return SimpleNamespace(predict=lambda *a, **kw: results)

    def test_load_and_detect(self):
        class Boxes:
            xyxy = [SimpleNamespace(cpu=lambda: SimpleNamespace(numpy=lambda: np.array([1.0, 2.0, 9.0, 8.0])))]
            conf = [SimpleNamespace(item=lambda: 0.75)]
            cls = [SimpleNamespace(item=lambda: 3)]

            def __len__(self):
                return 1

        box_list = Boxes()
        result = SimpleNamespace(boxes=box_list, names={0: "sheep"})
        mv = SimpleNamespace(weights_path="w.pt", config_json={"framework": "ultralytics", "conf_threshold": 0.4})
        fake = SimpleNamespace(YOLO=lambda path: self._model([result]))
        with mock.patch.dict(sys.modules, {"ultralytics": fake}):
            adapter = runner._load_detector(mv)
        (det,) = adapter.detect(np.zeros((4, 4, 3)))
        assert (det.bbox, det.class_id, det.class_name, adapter.conf) == ((1, 2, 9, 8), 3, "class_3", 0.4)
        no_names = SimpleNamespace(boxes=box_list)
        assert runner._UltralyticsAdapter(self._model([no_names]), mv).detect(None)[0].class_name == "class_3"
        assert runner._UltralyticsAdapter(self._model([]), mv).detect(None) == []
        empty = SimpleNamespace(boxes=None)
        assert runner._UltralyticsAdapter(self._model([empty]), mv).detect(None) == []

    def test_load_failure_falls_back(self):
        mv = ModelVersionFactory(weights_path="w.pt", config_json={"framework": "ultralytics"},
                                 framework="heuristic")
        with mock.patch.dict(sys.modules, {"ultralytics": None}):
            assert isinstance(runner._load_detector(mv), runner._GenericAdapter)


class TestExecute:
    def test_full_run_with_mlflow_gpu_and_batches(self, lab, settings):
        settings.CV_LAB_MLFLOW_TRACKING_URI = "file:./mlruns-test"
        calls = {"n": 0}

        def detect(rgb):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("detector glitch")
            if calls["n"] == 3:
                # гонка: во время прогона в датасет добавили размеченный кадр
                late = LabDatasetItem.objects.create(dataset=lab.ds, frame_index=99, width=16, height=16)
                LabAnnotation.objects.create(item=late, class_id=0, bbox_json={"abs": [0, 0, 4, 4]})
            return [Detection(bbox=(1, 1, 8, 8), score=0.9, class_id=0, class_name="sheep")] * 300

        mlflow = fake_mlflow()
        with mock.patch.object(runner, "_load_detector", return_value=SimpleNamespace(detect=detect)), \
                mock.patch.dict(sys.modules, {"pynvml": fake_pynvml(), "mlflow": mlflow}):
            summary = runner.execute_lab_run(lab.run.id)
        lab.run.refresh_from_db()
        assert lab.run.status == LabRun.Status.COMPLETED and lab.run.mlflow_run_id == "mlf-1"
        assert summary["n_predictions"] == LabPrediction.objects.filter(run=lab.run).count() == 600
        assert "precision" in summary and InferenceRun.objects.filter(pk=lab.run.inference_run_id).exists()
        mlflow.log_metrics.assert_called()
        mlflow.end_run.assert_called_once()

    def test_mlflow_disabled_and_metrics_helpers(self):
        with mock.patch.dict(sys.modules, {"mlflow": None}):
            assert runner._mlflow_start(SimpleNamespace()) is None
            runner._mlflow_log_metrics({"a": 1})
            runner._mlflow_end()
        mlflow = fake_mlflow()
        with mock.patch.dict(sys.modules, {"mlflow": mlflow}):
            runner._mlflow_log_metrics({"text": "x", "none": None})
        mlflow.log_metrics.assert_not_called()

    def test_already_running(self, lab):
        LabRun.objects.filter(pk=lab.run.pk).update(status=LabRun.Status.RUNNING, summary_json={"x": 1})
        assert runner.execute_lab_run(lab.run.id) == {"x": 1}

    def test_video_only_and_empty_runs_fail(self, lab):
        video = UploadedVideo.objects.create(tenant=lab.tenant, original_name="v.mp4", size_bytes=1)
        video_run = LabRun.objects.create(lab_session=lab.sess, uploaded_video=video,
                                          model_version=lab.run.model_version, kind=LabRun.Kind.OFFLINE_DATASET)
        bare_run = LabRun.objects.create(lab_session=lab.sess, model_version=lab.run.model_version,
                                         kind=LabRun.Kind.OFFLINE_DATASET)
        for run in (video_run, bare_run):
            with mock.patch.object(runner, "_load_detector", return_value=SimpleNamespace(detect=lambda r: [])), \
                    pytest.raises(ValueError):
                runner.execute_lab_run(run.id)
            run.refresh_from_db()
            assert run.status == LabRun.Status.FAILED
