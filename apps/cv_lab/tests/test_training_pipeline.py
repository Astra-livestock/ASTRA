"""
Конвейер дообучения (apps.cv_lab.training): экспорт датасета и регистрация
дообученной модели.

Ultralytics и PyTorch есть только в образе обучения, поэтому здесь модуль
ultralytics подменяется: проверяется всё, что делает наш код вокруг него —
выборки train/val, метрики эпохи, экспорт в ONNX, новая ModelVersion,
которую запускает основной образ (framework=onnx, путь относительно MEDIA_ROOT).
"""
import io
import sys
import types
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cv.models import ModelVersion
from apps.cv.tests.factories import ModelVersionFactory
from apps.cv_lab.models import LabAnnotation, LabDataset, LabDatasetItem, LabSession, LabTrainingJob, LabTrainingMetric
from apps.cv_lab.training.dataset_export import export_dataset_to_yolo


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 16), (10, 120, 30)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def dataset(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"
    tenant = TenantFactory()
    user = UserFactory(tenant=tenant, role="admin")
    session = LabSession.objects.create(tenant=tenant, name="sheep", created_by=user)
    ds = LabDataset.objects.create(
        lab_session=session, name="pen-1", kind=LabDataset.Kind.BBOX_DETECTION,
        classes_json=[{"id": 0, "name": "sheep"}, {"id": 7, "name": "ewe: ярка"}], num_classes=2,
    )
    for i in range(10):
        item = LabDatasetItem.objects.create(
            dataset=ds, frame_index=0, width=32, height=16,  # одинаковый frame_index — имена не должны совпасть
            image=SimpleUploadedFile(f"f{i}.png", _png(), content_type="image/png"),
        )
        LabAnnotation.objects.create(item=item, class_id=0, class_name="sheep",
                                     bbox_json={"norm": [0.1, 0.2, 0.5, 0.8]})
        if i == 0:
            LabAnnotation.objects.create(item=item, class_id=99, class_name="?", bbox_json={"norm": [0, 0, 1, 1]})
    return ds


@pytest.mark.django_db
def test_export_has_separate_validation_and_safe_yaml(dataset, tmp_path):
    result = export_dataset_to_yolo(dataset, tmp_path / "yolo")
    assert result["n_images"] == 10
    assert result["n_train"] > 0 and result["n_val"] > 0 and not result["val_is_train"]
    assert result["skipped_unknown_class"] == 1
    images = list((tmp_path / "yolo" / "images").rglob("*.png"))
    assert len(images) == 10, "кадры с одинаковым frame_index не должны перезаписывать друг друга"
    data_yaml = (tmp_path / "yolo" / "data.yaml").read_text(encoding="utf-8")
    assert "val: images/val" in data_yaml
    assert '1: "ewe: ярка"' in data_yaml  # двоеточие в имени класса не ломает YAML
    label = next((tmp_path / "yolo" / "labels").rglob("*.txt")).read_text(encoding="utf-8")
    assert label.splitlines()[0] == "0 0.300000 0.500000 0.400000 0.600000"


@pytest.mark.django_db
def test_tiny_dataset_flags_validation_on_train(dataset, tmp_path):
    for item in LabDatasetItem.objects.filter(dataset=dataset)[3:]:
        item.delete()
    result = export_dataset_to_yolo(dataset, tmp_path / "yolo")
    assert result["val_is_train"] is True
    assert "val: images/train" in (tmp_path / "yolo" / "data.yaml").read_text(encoding="utf-8")


class FakeYOLO:
    """Минимальная имитация ultralytics.YOLO для конвейера дообучения."""

    created: list = []

    def __init__(self, weights):
        self.weights = str(weights)
        self.callbacks = {}
        FakeYOLO.created.append(self.weights)

    def add_callback(self, name, fn):
        self.callbacks[name] = fn

    def train(self, *, data, epochs, project, name, **_kw):
        assert Path(data).is_file()
        weights_dir = Path(project) / name / "weights"
        weights_dir.mkdir(parents=True, exist_ok=True)
        (weights_dir / "best.pt").write_bytes(b"pt-weights")
        trainer = types.SimpleNamespace(epoch=epochs - 1, metrics={"metrics/mAP50(B)": 0.61,
                                                                  "metrics/mAP50-95(B)": 0.33},
                                        loss_items=[types.SimpleNamespace(item=lambda: 1.25)], optimizer=None)
        self.callbacks["on_train_epoch_end"](trainer)

    def export(self, *, format, imgsz, opset, dynamic):  # noqa: A002 — сигнатура Ultralytics
        assert (format, dynamic) == ("onnx", False)
        out = Path(self.weights).with_suffix(".onnx")  # как Ultralytics: рядом с весами
        out.write_bytes(b"onnx-model")
        return str(out)


@pytest.fixture
def fake_ultralytics(monkeypatch):
    FakeYOLO.created = []
    module = types.ModuleType("ultralytics")
    module.YOLO = FakeYOLO
    monkeypatch.setitem(sys.modules, "ultralytics", module)
    monkeypatch.setitem(sys.modules, "mlflow", None)  # MLflow необязателен
    return FakeYOLO


@pytest.mark.django_db
def test_training_registers_onnx_model_usable_by_main_image(dataset, fake_ultralytics, settings):
    from apps.cv_lab.training.yolo_trainer import execute_training_job

    base = ModelVersionFactory(name="sheep-detector", version="1.0.0", framework="onnx",
                               weights_path="models/ssd.onnx")
    job = LabTrainingJob.objects.create(lab_session=dataset.lab_session, dataset=dataset, base_model_version=base,
                                        params_json={"epochs": 3, "imgsz": 320})
    result = execute_training_job(job.id)

    job.refresh_from_db()
    mv = ModelVersion.objects.get(pk=result["output_model_version_id"])
    assert job.status == LabTrainingJob.Status.COMPLETED and job.output_model_version_id == mv.pk
    assert mv.tenant_id == dataset.lab_session.tenant_id and base.tenant_id is None  # видна только хозяйству
    # ONNX-базу дообучить нельзя — старт с предобученной YOLO
    assert fake_ultralytics.created[0] == "yolo11n.pt"
    assert mv.framework == "onnx" and mv.status == ModelVersion.Status.DRAFT
    assert mv.weights_path == f"cv_lab/training/{job.id}/best.onnx"  # относительно MEDIA_ROOT
    assert (Path(settings.MEDIA_ROOT) / mv.weights_path).read_bytes() == b"onnx-model"
    assert mv.config_json["output_format"] == "yolo" and mv.config_json["input_size"] == 320
    assert mv.config_json["class_names"] == {"0": "sheep", "1": "ewe: ярка"}
    assert mv.config_json["pt_weights"] == f"cv_lab/training/{job.id}/best.pt"
    metric = LabTrainingMetric.objects.get(job=job)
    assert (metric.epoch, metric.map_50, metric.train_loss) == (3, pytest.approx(0.61), pytest.approx(1.25))
    assert job.best_metrics_json["val_is_train"] is False and job.best_metrics_json["n_val"] > 0


@pytest.mark.parametrize(("shape", "expected"), [
    ([1, 300, 6], "yolo_end2end"),  # YOLOv10 / YOLO26: готовые рамки без NMS
    ([1, 6, 8400], "yolo"),         # обычная голова, 2 класса: 4 + 2 = 6 строк
    ([1, 84, 8400], "yolo"),
])
def test_onnx_output_format_from_exported_shape(monkeypatch, tmp_path, shape, expected):
    import onnxruntime as ort

    from apps.cv_lab.training.yolo_trainer import _onnx_output_format

    session = types.SimpleNamespace(get_outputs=lambda: [types.SimpleNamespace(shape=shape)])
    monkeypatch.setattr(ort, "InferenceSession", lambda path, providers: session)
    assert _onnx_output_format(tmp_path / "best.onnx") == expected


@pytest.mark.django_db
def test_second_finetune_starts_from_previous_pt(dataset, fake_ultralytics, settings):
    from apps.cv_lab.training.yolo_trainer import execute_training_job

    base = ModelVersionFactory(name="sheep-detector", version="1.0.0", framework="onnx")
    first = LabTrainingJob.objects.create(lab_session=dataset.lab_session, dataset=dataset, base_model_version=base,
                                          params_json={"epochs": 1})
    mv1 = ModelVersion.objects.get(pk=execute_training_job(first.id)["output_model_version_id"])
    second = LabTrainingJob.objects.create(lab_session=dataset.lab_session, dataset=dataset, base_model_version=mv1,
                                           params_json={"epochs": 1})
    execute_training_job(second.id)
    assert fake_ultralytics.created[-2] == str(Path(settings.MEDIA_ROOT) / mv1.config_json["pt_weights"])


@pytest.mark.django_db
def test_training_without_best_weights_fails_job(dataset, fake_ultralytics, monkeypatch):
    from apps.cv_lab.training.yolo_trainer import execute_training_job

    monkeypatch.setattr(FakeYOLO, "train", lambda self, **kw: None)
    job = LabTrainingJob.objects.create(lab_session=dataset.lab_session, dataset=dataset,
                                        base_model_version=ModelVersionFactory(), params_json={"epochs": 1})
    with pytest.raises(RuntimeError, match="best.pt"):
        execute_training_job(job.id)
    job.refresh_from_db()
    assert job.status == LabTrainingJob.Status.FAILED and "best.pt" in job.error_message
    assert job.output_model_version_id is None


@pytest.mark.django_db
def test_promote_rejects_unknown_status(dataset):
    from rest_framework.test import APIClient

    from apps.accounts.tests.tokens import bearer_token

    admin = dataset.lab_session.created_by
    out = ModelVersionFactory(framework="onnx")
    job = LabTrainingJob.objects.create(lab_session=dataset.lab_session, dataset=dataset,
                                        base_model_version=ModelVersionFactory(), output_model_version=out)
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {bearer_token(admin)}")
    url = f"/api/cv/lab/training-jobs/{job.pk}/promote/"
    assert api.post(url, {"status": "hacked"}, format="json").status_code == 400
    assert api.post(url, {"status": "production"}, format="json").status_code == 200
    out.refresh_from_db()
    assert out.status == ModelVersion.Status.PRODUCTION
