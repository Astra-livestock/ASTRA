"""
Лаборатория CV, оставшиеся ветки: подписи моделей, админка аудита, команда
диагностики, сервисы (метрики подсчёта, спорные кадры, proxy GT, извлечение
кадров, источник камеры), снимок окружения и дообучение (MLflow, ошибки
callback, пустой датасет).
"""
import io
import sys
import types
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest
from django.contrib.admin.sites import site
from django.core.files.base import ContentFile
from django.core.management import call_command
from PIL import Image

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras.tests.factories import CameraDeviceFactory
from apps.core.tests.factories import SpeciesFactory
from apps.cv.models import CountingCorrection, CountingSession, DifficultFrame, UploadedVideo
from apps.cv.tests.factories import ModelVersionFactory
from apps.cv_lab.models import (
    LabAnnotation,
    LabAuditLog,
    LabCountingGT,
    LabDataset,
    LabDatasetItem,
    LabLiveSession,
    LabLiveTick,
    LabMetricSnapshot,
    LabPrediction,
    LabRun,
    LabSession,
    LabTrainingJob,
    LabTrainingMetric,
)
from apps.cv_lab.serializers import LabDatasetItemSerializer
from apps.cv_lab.services import camera_grab, system_info
from apps.cv_lab.services.counting_runner import evaluate_counting_for_run
from apps.cv_lab.services.difficult_to_dataset import promote_difficult_frames
from apps.cv_lab.services.frame_extractor import create_dataset_from_video
from apps.cv_lab.services.proxy_gt import build_gt_from_corrections
from apps.cv_lab.training import yolo_trainer
from apps.cv_lab.training.dataset_export import export_dataset_to_yolo

NOW = datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC)


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")


@pytest.fixture
def env(db):
    tenant = TenantFactory()
    user = UserFactory(tenant=tenant, role="admin")
    sess = LabSession.objects.create(tenant=tenant, name="lab", created_by=user)
    ds = LabDataset.objects.create(lab_session=sess, name="d1")
    item = LabDatasetItem.objects.create(dataset=ds, frame_index=4, width=10, height=10)
    mv = ModelVersionFactory()
    run = LabRun.objects.create(lab_session=sess, dataset=ds, model_version=mv, kind=LabRun.Kind.OFFLINE_DATASET)
    camera = CameraDeviceFactory(tenant=tenant)
    return SimpleNamespace(tenant=tenant, user=user, sess=sess, ds=ds, item=item, mv=mv, run=run, camera=camera)


def png_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (6, 4)).save(buf, format="PNG")
    return buf.getvalue()


def counting_session(env, raw_in=3, raw_out=1):
    return CountingSession.objects.create(tenant=env.tenant, camera=env.camera, species=SpeciesFactory(),
                                          raw_count_in=raw_in, raw_count_out=raw_out)


class TestModelsAdmin:
    def test_str(self, env):
        live = LabLiveSession.objects.create(lab_session=env.sess, camera=env.camera, model_version=env.mv)
        job = LabTrainingJob.objects.create(lab_session=env.sess, base_model_version=env.mv, dataset=env.ds)
        objects = [
            (env.sess, "lab"),
            (LabAuditLog(action="x.y", created_at=NOW), "— — x.y"),
            (LabAuditLog(action="x.y", user=env.user, created_at=NOW), env.user.email),
            (env.ds, "d1"),
            (env.item, "frame#4 of d1"),
            (LabAnnotation(item=env.item, class_name="ewe"), "ewe on frame#4"),
            (LabCountingGT(dataset=env.ds, gt_count_in=2, gt_count_out=1), "GT in=2 out=1"),
            (env.run, str(env.mv)),
            (LabPrediction(run=env.run, frame_index=3, score=0.5), "кадр 3, оценка 0.50"),
            (LabMetricSnapshot(run=env.run, kind="detection"), str(env.mv)),
            (live, "Реальное время:"),
            (LabLiveTick(live_session=live, ts=NOW, num_detections=2), "05:06:07: детекций — 2"),
            (job, "Дообучение"),
            (LabTrainingMetric(job=job, epoch=3), "эпоха 3"),
        ]
        for obj, part in objects:
            assert part in str(obj)

    def test_audit_admin_is_read_only(self, rf):
        model_admin = site._registry[LabAuditLog]
        request = rf.get("/")
        assert not any((model_admin.has_add_permission(request), model_admin.has_change_permission(request),
                        model_admin.has_delete_permission(request)))

    def test_item_serializer_broken_storage(self, env):
        env.item.image.name = "x.png"
        with mock.patch("django.core.files.storage.FileSystemStorage.url", side_effect=RuntimeError("s3 down")):
            assert LabDatasetItemSerializer().get_image_url(env.item) is None


class TestHardwareReportCommand:
    def run(self, snapshot):
        out = io.StringIO()
        with mock.patch("apps.cv_lab.management.commands.cv_hardware_report.get_system_snapshot",
                        return_value=snapshot):
            call_command("cv_hardware_report", stdout=out)
        return out.getvalue()

    def test_full_snapshot(self):
        text = self.run({
            "environment": {"is_wsl": True, "note": "контейнер", "in_container": True,
                            "container_indicators": ["cgroup"]},
            "gpu": {"available": True, "devices": [{"index": 0, "name": "GPU-X"}]},
            "torch": {"installed": True, "version": "2.5", "note": "CPU-сборка"},
            "onnxruntime": {"installed": True, "version": "1.20", "providers": ["CPUExecutionProvider"]},
            "libraries": {"numpy": "2.1", "missing": None},
        })
        assert "WSL2" in text and "GPU-X" in text and "CPU-сборка" in text and "numpy=2.1" in text

    def test_minimal_snapshot(self):
        text = self.run({"gpu": {"available": False, "status": "no_library", "reason": "нет", "note": "подсказка"}})
        assert "подсказка" in text and "не установлен" in text


@pytest.mark.django_db
class TestCountingRunner:
    def test_unavailable_cases(self, env):
        assert evaluate_counting_for_run(env.run.id)["reason"] == "no LabCountingGT"
        video = UploadedVideo.objects.create(tenant=env.tenant, original_name="v.mp4", size_bytes=1)
        LabCountingGT.objects.create(dataset=env.ds, source_video=video, gt_count_in=1)
        assert evaluate_counting_for_run(env.run.id)["reason"] == "no matched counting sessions"
        run = LabRun.objects.create(lab_session=env.sess, model_version=env.mv, kind=LabRun.Kind.OFFLINE_VIDEO)
        assert evaluate_counting_for_run(run.id)["reason"] == "run has no dataset"

    def test_keeps_existing_summary(self, env):
        LabCountingGT.objects.create(dataset=env.ds, counting_session=counting_session(env), gt_count_in=3)
        LabRun.objects.filter(pk=env.run.pk).update(summary_json={"map_50": 0.4})
        assert evaluate_counting_for_run(env.run.id)["available"]
        env.run.refresh_from_db()
        assert env.run.summary_json["map_50"] == 0.4 and "mae_total" in str(env.run.summary_json)


@pytest.mark.django_db
class TestDifficultAndProxy:
    def test_promote_filters_duplicates_and_broken_previews(self, env):
        video = UploadedVideo.objects.create(tenant=env.tenant, original_name="v.mp4", size_bytes=1)
        good = DifficultFrame.objects.create(tenant=env.tenant, uploaded_video=video, frame_index=1,
                                             reason=DifficultFrame.Reason.choices[0][0])
        good.preview_image.save("p.png", ContentFile(png_bytes()))
        broken = DifficultFrame.objects.create(tenant=env.tenant, uploaded_video=video, frame_index=2,
                                               reason=DifficultFrame.Reason.choices[0][0])
        broken.preview_image.name = "missing/p.png"
        broken.save()
        DifficultFrame.objects.create(tenant=env.tenant, uploaded_video=video, frame_index=3,
                                      reason=DifficultFrame.Reason.choices[-1][0])
        reason = DifficultFrame.Reason.choices[0][0]
        first = promote_difficult_frames(dataset=env.ds, reason=reason)
        assert (first["created"], first["skipped"]) == (2, 0)
        assert promote_difficult_frames(dataset=env.ds, reason=reason)["skipped"] == 2
        item = env.ds.items.get(frame_index=1)
        assert (item.width, item.height) == (6, 4)

    def test_proxy_gt_for_selected_sessions(self, env):
        chosen, other = counting_session(env), counting_session(env)
        for cs in (chosen, other):
            CountingCorrection.objects.create(tenant=env.tenant, session=cs, before_count_in=3, before_count_out=1,
                                              after_count_in=5, after_count_out=1,
                                              reason=CountingCorrection.Reason.MISSED, corrected_by=env.user)
        assert build_gt_from_corrections(dataset=env.ds, sessions=[chosen])["created"] == 1
        assert LabCountingGT.objects.get().counting_session == chosen

    def test_extract_requires_file(self, env):
        video = UploadedVideo.objects.create(tenant=env.tenant, original_name="v.mp4", size_bytes=1)
        with pytest.raises(ValueError):
            create_dataset_from_video(dataset=env.ds, uploaded_video=video)


class TestCameraSource:
    @pytest.mark.parametrize("kind,cfg,expected", [
        ("video_file", {"path": "a.mp4"}, "a.mp4"),
        ("rtsp", {"url": "rtsp://cam"}, "rtsp://cam"),
        ("webcam", {"device_index": "2"}, 2),
        ("zed2i", {"video_file": "b.mp4"}, "b.mp4"),
        ("zed2i", {}, 0),
    ])
    def test_resolve(self, kind, cfg, expected):
        assert camera_grab._resolve_source(SimpleNamespace(kind=kind, config_json=cfg)) == expected

    def test_open_capture(self):
        cap = mock.Mock(isOpened=mock.Mock(return_value=True))
        cv2 = types.ModuleType("cv2")
        cv2.VideoCapture = mock.Mock(return_value=cap)
        camera = SimpleNamespace(kind="webcam", config_json={})
        with mock.patch.dict(sys.modules, {"cv2": cv2}):
            with camera_grab.open_capture(camera) as got:
                assert got is cap
            cap.release.assert_called_once()
            cap.isOpened.return_value = False
            with pytest.raises(RuntimeError), camera_grab.open_capture(camera):
                pass
        assert cap.release.call_count == 2


class TestSystemInfo:
    def test_probes(self, monkeypatch):
        assert system_info._safe_call(lambda: 1 / 0) is None
        with mock.patch("builtins.open", mock.mock_open(read_data="0::/kubepods/x")):
            assert system_info._read_proc_cgroup() == "0::/kubepods/x"
        with mock.patch("builtins.open", side_effect=FileNotFoundError):  # Windows / без procfs
            assert system_info._read_proc_cgroup() is None
        monkeypatch.setattr(system_info.os.path, "exists", lambda p: False)
        monkeypatch.setattr(system_info, "_read_proc_cgroup", lambda: None)
        monkeypatch.setenv("container", "podman")
        assert system_info._detect_container()["indicators"] == ["env"]
        monkeypatch.delenv("container")
        monkeypatch.setattr(system_info.platform, "release", lambda: "5.15-microsoft-standard-WSL2")
        assert "WSL2" in system_info._environment_snapshot()["note"]

    def nvml(self, count=1, **overrides):
        m = types.ModuleType("pynvml")
        m.NVML_TEMPERATURE_GPU = 0
        m.nvmlInit = lambda: None
        m.nvmlDeviceGetCount = lambda: count
        m.nvmlDeviceGetHandleByIndex = lambda i: i
        m.nvmlDeviceGetMemoryInfo = lambda h: SimpleNamespace(total=2 ** 30, used=2 ** 29)
        m.nvmlDeviceGetUtilizationRates = lambda h: SimpleNamespace(gpu=1, memory=2)
        m.nvmlDeviceGetTemperature = mock.Mock(side_effect=RuntimeError("no sensor"))
        m.nvmlDeviceGetName = lambda h: "GPU"
        for key, value in overrides.items():
            setattr(m, key, value)
        return m

    def test_gpu_variants(self):
        with mock.patch.dict(sys.modules, {"pynvml": self.nvml()}):
            gpu = system_info._gpu_snapshot()
        assert gpu["devices"][0]["temperature_c"] is None and gpu["devices"][0]["name"] == "GPU"
        with mock.patch.dict(sys.modules, {"pynvml": self.nvml(count=0)}):
            assert system_info._gpu_snapshot()["status"] == "no_driver_or_gpu"
        broken = self.nvml(nvmlDeviceGetCount=mock.Mock(side_effect=RuntimeError("bus")))
        with mock.patch.dict(sys.modules, {"pynvml": broken}):
            assert system_info._gpu_snapshot()["status"] == "query_error"

    def test_onnx_missing(self):
        with mock.patch.dict(sys.modules, {"onnxruntime": None}):
            assert system_info._onnx_snapshot() == {"installed": False}


@pytest.mark.django_db
class TestTraining:
    def test_callback_with_optimizer_and_mlflow(self, env):
        job = LabTrainingJob.objects.create(lab_session=env.sess, base_model_version=env.mv, dataset=env.ds,
                                            params_json={"epochs": 2})
        mlflow = types.ModuleType("mlflow")
        mlflow.log_metrics = mock.Mock()
        trainer = SimpleNamespace(epoch=0, metrics={"metrics/mAP50(B)": 0.5}, loss_items=[np.float32(1.5)],
                                  optimizer=SimpleNamespace(param_groups=[{"lr": 0.01}]))
        with mock.patch.dict(sys.modules, {"mlflow": mlflow}):
            yolo_trainer._yolo_callback(job)(trainer)
        metric = LabTrainingMetric.objects.get(job=job)
        assert metric.lr == 0.01 and metric.train_loss == 1.5 and mlflow.log_metrics.called
        yolo_trainer._yolo_callback(job)(SimpleNamespace(metrics=1))  # ошибка только в журнал

    def test_already_running_and_empty_dataset(self, env):
        job = LabTrainingJob.objects.create(lab_session=env.sess, base_model_version=env.mv, dataset=env.ds,
                                            status=LabTrainingJob.Status.RUNNING)
        assert yolo_trainer.execute_training_job(job.id) == {}
        for export in ({"n_images": 0, "n_labels": 0}, {"n_images": 3, "n_labels": 0}):
            with mock.patch("apps.cv_lab.training.dataset_export.export_dataset_to_yolo", return_value=export),                     mock.patch.dict(sys.modules, {"ultralytics": SimpleNamespace(YOLO=mock.Mock())}),                     pytest.raises(ValueError):
                yolo_trainer._execute_inner(job)

    def test_mlflow_tracking(self, env, settings, tmp_path):
        settings.CV_LAB_MLFLOW_TRACKING_URI = "file:./mlruns"
        job = LabTrainingJob.objects.create(lab_session=env.sess, base_model_version=env.mv, dataset=env.ds)
        mlflow = types.ModuleType("mlflow")
        for name in ("set_tracking_uri", "set_experiment", "log_params", "end_run"):
            setattr(mlflow, name, mock.Mock())
        mlflow.start_run = mock.Mock(return_value=SimpleNamespace(info=SimpleNamespace(run_id="mlf-1")))
        export = {"n_images": 1, "n_labels": 1, "n_train": 1, "n_val": 1, "data_yaml": "d.yaml",
                  "val_is_train": True, "class_names": ["sheep"]}

        def train(*, project, name, **_kw):
            weights = Path(project) / name / "weights"
            weights.mkdir(parents=True)
            (weights / "best.pt").write_bytes(b"pt")

        def export_onnx(**_kw):
            out = tmp_path / "best.onnx"
            out.write_bytes(b"onnx")
            return str(out)

        model = mock.Mock(train=mock.Mock(side_effect=train), export=mock.Mock(side_effect=export_onnx))
        ultralytics = types.ModuleType("ultralytics")
        ultralytics.YOLO = mock.Mock(return_value=model)
        with mock.patch("apps.cv_lab.training.dataset_export.export_dataset_to_yolo", return_value=export),                 mock.patch.dict(sys.modules, {"mlflow": mlflow, "ultralytics": ultralytics}):
            result = yolo_trainer._execute_inner(job)
        assert result["output_model_version_id"] and job.mlflow_run_id == "mlf-1"
        mlflow.set_tracking_uri.assert_called_once_with("file:./mlruns")
        mlflow.end_run.assert_called_once()

    def test_export_skips_unreadable_images_and_boxes_without_norm(self, env, tmp_path):
        env.item.image.name = "missing.png"
        env.item.save()
        good = LabDatasetItem.objects.create(dataset=env.ds, frame_index=5, width=6, height=4)
        good.image.save("g.png", ContentFile(png_bytes()))
        LabAnnotation.objects.create(item=good, class_id=0, class_name="sheep", bbox_json={"abs": [0, 0, 1, 1]})
        result = export_dataset_to_yolo(env.ds, tmp_path / "yolo")
        assert result["n_images"] == 1 and result["n_labels"] == 0
