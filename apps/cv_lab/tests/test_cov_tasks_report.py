"""
Задачи Celery лаборатории (вызываются напрямую, сервисы подменены) и
PDF-отчёт прогона: графики matplotlib/seaborn, HTML-шаблон, путь в summary.
"""
import sys
from types import SimpleNamespace
from unittest import mock

import pytest

from apps.accounts.tests.factories import TenantFactory
from apps.cameras.tests.factories import CameraDeviceFactory
from apps.cv.models import UploadedVideo
from apps.cv.tests.factories import ModelVersionFactory
from apps.cv_lab import tasks
from apps.cv_lab.models import (
    LabDataset,
    LabLiveSession,
    LabMetricSnapshot,
    LabRun,
    LabSession,
    LabTrainingJob,
)
from apps.cv_lab.services import report

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    return tmp_path / "media"


@pytest.fixture
def env():
    tenant = TenantFactory()
    sess = LabSession.objects.create(tenant=tenant, name="lab")
    ds = LabDataset.objects.create(lab_session=sess, name="d", classes_json=[{"id": 0, "name": "sheep"}])
    mv = ModelVersionFactory()
    run = LabRun.objects.create(lab_session=sess, dataset=ds, model_version=mv, kind=LabRun.Kind.OFFLINE_DATASET)
    return SimpleNamespace(tenant=tenant, sess=sess, ds=ds, mv=mv, run=run)


class TestProgress:
    def test_roundtrip_and_cache_errors(self):
        tasks.report_dataset_progress("d1", pct=140, stage="x", extra={"n": 1})
        assert tasks.read_dataset_progress("d1") == {"pct": 100, "stage": "x", "n": 1}
        with mock.patch.object(tasks.cache, "set", side_effect=RuntimeError("redis")):
            tasks.report_dataset_progress("d1", pct=1, stage="y")
        with mock.patch.object(tasks.cache, "get", side_effect=RuntimeError("redis")):
            assert tasks.read_dataset_progress("d1") is None


class TestTasks:
    def test_extract_frames(self, env):
        video = UploadedVideo.objects.create(tenant=env.tenant, original_name="v.mp4", size_bytes=1)
        target = "apps.cv_lab.services.frame_extractor.create_dataset_from_video"
        with mock.patch(target, return_value={"created": 3}):
            assert tasks.lab_extract_frames_task(str(env.ds.id), str(video.id), 5, 10) == {"created": 3}
        with mock.patch(target, side_effect=RuntimeError("codec")), pytest.raises(RuntimeError):
            tasks.lab_extract_frames_task(str(env.ds.id), str(video.id))
        assert tasks.read_dataset_progress(str(env.ds.id))["stage"] == "failed"

    def test_execute_run(self, env):
        with mock.patch("apps.cv_lab.services.runner.execute_lab_run", return_value={"ok": 1}):
            assert tasks.execute_lab_run_task(str(env.run.id)) == {"ok": 1}
        LabRun.objects.filter(pk=env.run.pk).update(status=LabRun.Status.RUNNING, summary_json={"s": 1})
        assert tasks.execute_lab_run_task(str(env.run.id)) == {"s": 1}

    def test_pdf_promote_train_live(self, env):
        with mock.patch("apps.cv_lab.services.report.render_run_pdf", return_value="r.pdf"):
            assert tasks.generate_lab_pdf_task(str(env.run.id)) == {"report_pdf_path": "r.pdf"}
        with mock.patch("apps.cv_lab.services.difficult_to_dataset.promote_difficult_frames",
                        return_value={"promoted": 2}) as promote:
            assert tasks.promote_difficult_frames_task(str(env.ds.id), "low_confidence", 5) == {"promoted": 2}
        assert promote.call_args.kwargs["limit"] == 5
        job = LabTrainingJob.objects.create(lab_session=env.sess, base_model_version=env.mv, dataset=env.ds)
        with mock.patch("apps.cv_lab.training.yolo_trainer.execute_training_job", return_value={"done": True}):
            assert tasks.train_lab_model_task(str(job.id)) == {"done": True}
        live = LabLiveSession.objects.create(lab_session=env.sess, camera=CameraDeviceFactory(tenant=env.tenant),
                                             model_version=env.mv)
        with mock.patch("apps.cv_lab.services.live_runner.run_live_session", return_value={"n_frames": 0}):
            assert tasks.run_live_session_task(str(live.id)) == {"n_frames": 0}

    @pytest.mark.parametrize("kind,func", [("coco", "import_coco_json"), ("yolo", "import_yolo_zip"),
                                           ("voc", "import_pascal_voc_zip"), ("csv", "import_csv_counts")])
    def test_import_kinds_remove_temp_file(self, env, tmp_path, kind, func):
        upload = tmp_path / f"upload.{kind}"
        upload.write_bytes(b"data")
        with mock.patch(f"apps.cv_lab.importers.{func}", return_value={"created": 1}):
            assert tasks.lab_import_dataset_task(str(env.ds.id), str(upload), kind) == {"created": 1}
        assert not upload.exists()

    def test_import_unknown_kind(self, env, tmp_path):
        upload = tmp_path / "upload.bin"
        upload.write_bytes(b"data")
        with pytest.raises(ValueError):
            tasks.lab_import_dataset_task(str(env.ds.id), str(upload), "xml")
        assert not upload.exists()
        assert tasks.read_dataset_progress(str(env.ds.id))["stage"] == "failed"


class TestCharts:
    def test_pr_curve(self):
        assert report._png_from_pr_curve({}) == ""
        png = report._png_from_pr_curve({"available": True, "recall": [0, 0.5, 1], "precision": [1, 0.8, 0.5],
                                         "average_precision": 0.7})
        assert png.startswith("data:image/png;base64,")

    def test_confusion_matrix(self):
        assert report._png_from_confusion_matrix({}, []) == ""
        pytest.importorskip("seaborn")
        png = report._png_from_confusion_matrix({"matrix": [[3, 1], [0, 2]]}, [{"name": "sheep"}])
        assert png.startswith("data:image/png;base64,")

    def test_confidence_hist(self):
        assert report._png_from_confidence_hist({}) == ""
        assert report._png_from_confidence_hist({"available": True, "confidence_histogram": {}}) == ""
        png = report._png_from_confidence_hist({"available": True, "confidence_histogram": {
            "edges": [0, 0.5, 1], "counts": [3, 5]}})
        malformed = report._png_from_confidence_hist({"available": True, "confidence_histogram": {
            "edges": [0.5], "counts": [3]}})
        assert png.startswith("data:image/png") and malformed == ""


class TestRenderPdf:
    def test_writes_pdf_and_stores_path(self, env, media):
        written = []
        fake_weasy = SimpleNamespace(HTML=lambda string: SimpleNamespace(
            write_pdf=lambda path: (written.append(string), open(path, "wb").write(b"%PDF"))))
        LabMetricSnapshot.objects.create(run=env.run, kind="detection", data_json={
            "pr_curve": {"available": True, "recall": [0, 1], "precision": [1, 0.5]}})
        LabMetricSnapshot.objects.create(run=env.run, kind="behavioral", data_json={"available": False})
        with mock.patch.dict(sys.modules, {"weasyprint": fake_weasy}):
            rel = report.render_run_pdf(env.run.id)
        assert (media / rel).read_bytes() == b"%PDF" and "data:image/png" in written[0]
        env.run.refresh_from_db()
        assert env.run.summary_json["report_pdf_path"] == rel

    def test_run_without_dataset(self, env, media):
        run = LabRun.objects.create(lab_session=env.sess, model_version=env.mv, kind=LabRun.Kind.OFFLINE_DATASET,
                                    summary_json={"n": 1})
        fake_weasy = SimpleNamespace(HTML=lambda string: SimpleNamespace(write_pdf=lambda path: None))
        with mock.patch.dict(sys.modules, {"weasyprint": fake_weasy}):
            assert report.render_run_pdf(run.id).endswith("report.pdf")
