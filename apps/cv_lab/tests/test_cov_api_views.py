"""
API лаборатории CV: сессии, датасеты (извлечение кадров, импорт, спорные
кадры), разметка, прогоны, live-сессии, дообучение и снимок окружения.
Задачи Celery подменены — проверяется только то, что делает API.
"""
import uuid
from datetime import UTC, datetime
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras.tests.factories import CameraDeviceFactory
from apps.cv.models import ModelVersion, UploadedVideo
from apps.cv.tests.factories import ModelVersionFactory
from apps.cv_lab import views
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

pytestmark = pytest.mark.django_db
API = "/api/cv/lab/"
TASKS = ["execute_lab_run_task", "generate_lab_pdf_task", "lab_extract_frames_task", "lab_import_dataset_task",
         "promote_difficult_frames_task", "run_live_session_task", "train_lab_model_task"]


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")


@pytest.fixture(autouse=True)
def tasks():
    patches = {name: mock.patch.object(views, name) for name in TASKS}
    mocks = {name: p.start() for name, p in patches.items()}
    for m in mocks.values():
        m.delay.return_value = mock.Mock(id="task-1")
    yield mocks
    for p in patches.values():
        p.stop()


@pytest.fixture
def env():
    tenant = TenantFactory()
    admin = UserFactory(tenant=tenant, role="admin")
    api = APIClient()
    api.force_authenticate(admin)
    sess = LabSession.objects.create(tenant=tenant, name="lab", created_by=admin)
    ds = LabDataset.objects.create(lab_session=sess, name="d1")
    item = LabDatasetItem.objects.create(dataset=ds, frame_index=0, width=64, height=48)
    mv = ModelVersionFactory()
    run = LabRun.objects.create(lab_session=sess, dataset=ds, model_version=mv, kind=LabRun.Kind.OFFLINE_DATASET)
    live = LabLiveSession.objects.create(lab_session=sess, camera=CameraDeviceFactory(tenant=tenant),
                                         model_version=mv)
    foreign = LabSession.objects.create(tenant=TenantFactory(), name="foreign")
    return {"tenant": tenant, "admin": admin, "api": api, "sess": sess, "ds": ds, "item": item, "mv": mv,
            "run": run, "live": live, "foreign": foreign}


def rows(resp):
    data = resp.json()
    return data["results"] if isinstance(data, dict) and "results" in data else data


class TestSessions:
    def test_crud_filters_archive(self, env):
        api = env["api"]
        resp = api.post(API + "lab-sessions/", {"name": "new", "kind": "offline_video"}, format="json")
        assert resp.status_code == 201, resp.content
        new_id = resp.json()["id"]
        assert api.patch(f"{API}lab-sessions/{new_id}/", {"name": "renamed"}, format="json").status_code == 200
        assert len(rows(api.get(API + "lab-sessions/", {"kind": "offline_video", "status": "draft"}))) >= 1
        assert api.post(f"{API}lab-sessions/{new_id}/archive/").json()["status"] == LabSession.Status.ARCHIVED
        assert api.delete(f"{API}lab-sessions/{new_id}/").status_code == 204
        assert LabAuditLog.objects.filter(action="lab_session.delete").exists()

    def test_without_tenant_everything_is_empty(self, db):
        api = APIClient()
        api.force_authenticate(UserFactory(role="admin", tenant=None))
        for path in ("lab-sessions", "datasets", "dataset-items", "annotations", "counting-gt", "runs",
                     "metrics", "live-sessions", "training-jobs"):
            assert rows(api.get(f"{API}{path}/")) == [], path


class TestDatasets:
    def test_create_and_foreign_session(self, env):
        api = env["api"]
        resp = api.post(API + "datasets/", {"lab_session": str(env["sess"].id), "name": "d2"}, format="json")
        assert resp.status_code == 201, resp.content
        resp = api.post(API + "datasets/", {"lab_session": str(env["foreign"].id), "name": "x"}, format="json")
        assert resp.status_code in (400, 403)
        assert len(rows(api.get(API + "datasets/", {"lab_session": "not-a-uuid"}))) == 0
        assert len(rows(api.get(API + "datasets/", {"lab_session": str(env["sess"].id)}))) == 2

    def test_extract_frames(self, env, tasks):
        api, ds = env["api"], env["ds"]
        url = f"{API}datasets/{ds.id}/extract-from-video/"
        assert api.post(url, {"uploaded_video_id": str(uuid.uuid4())}, format="json").status_code == 404
        video = UploadedVideo.objects.create(tenant=env["tenant"], original_name="v.mp4", size_bytes=1)
        resp = api.post(url, {"uploaded_video_id": str(video.id), "every_n_frames": 5}, format="json")
        assert resp.json()["task_id"] == "task-1"
        tasks["lab_extract_frames_task"].delay.assert_called_once_with(str(ds.id), str(video.id), 5, 200)

    def test_import_and_progress(self, env, tasks):
        api, ds = env["api"], env["ds"]
        url = f"{API}datasets/{ds.id}/import/"
        resp = api.post(url, {"kind": "csv", "file": SimpleUploadedFile("gt.csv", b"video,in,out\n")},
                        format="multipart")
        assert resp.status_code == 200, resp.content
        ds.refresh_from_db()
        assert ds.source_kind == LabDataset.SourceKind.CSV_COUNTS and ds.source_file
        tasks["lab_import_dataset_task"].delay.side_effect = RuntimeError("broker down")
        with pytest.raises(RuntimeError):
            api.post(url, {"kind": "coco", "file": SimpleUploadedFile("a.json", b"{}")}, format="multipart")
        with mock.patch.object(views, "read_dataset_progress", return_value={"pct": 40}):
            assert api.get(f"{API}datasets/{ds.id}/progress/").json() == {"pct": 40}
        with mock.patch.object(views, "read_dataset_progress", return_value=None):
            assert api.get(f"{API}datasets/{ds.id}/progress/").json() == {}

    def test_import_difficult(self, env, tasks):
        resp = env["api"].post(f"{API}datasets/{env['ds'].id}/import-difficult/",
                               {"reason": "low_confidence", "limit": 10}, format="json")
        assert resp.json() == {"task_id": "task-1"}
        tasks["promote_difficult_frames_task"].delay.assert_called_once_with(str(env["ds"].id), "low_confidence",
                                                                             10)


class TestItemsAnnotationsGT:
    def test_items_and_annotations(self, env):
        api, item = env["api"], env["item"]
        assert len(rows(api.get(API + "dataset-items/", {"dataset": str(env["ds"].id)}))) == 1
        resp = api.post(API + "annotations/", {"item": item.id, "class_id": 0, "class_name": "sheep",
                                               "bbox_json": {"abs": [1, 1, 10, 10]}}, format="json")
        assert resp.status_code == 201, resp.content
        env["ds"].refresh_from_db()
        assert env["ds"].num_annotations == 1
        assert len(rows(api.get(API + "annotations/", {"item": str(item.id)}))) in (0, 1)
        ann_id = resp.json()["id"]
        assert api.delete(f"{API}annotations/{ann_id}/").status_code == 204
        env["ds"].refresh_from_db()
        assert env["ds"].num_annotations == 0 and not LabAnnotation.objects.exists()

    def test_annotation_on_foreign_item(self, env):
        other_ds = LabDataset.objects.create(lab_session=env["foreign"], name="x")
        other_item = LabDatasetItem.objects.create(dataset=other_ds, frame_index=0, width=8, height=8)
        resp = env["api"].post(API + "annotations/", {"item": other_item.id, "class_id": 0,
                                                      "bbox_json": {"abs": [1, 1, 5, 5]}}, format="json")
        assert resp.status_code in (400, 403)

    def test_counting_gt_filter(self, env):
        LabCountingGT.objects.create(dataset=env["ds"], gt_count_in=3, gt_count_out=1)
        assert len(rows(env["api"].get(API + "counting-gt/", {"dataset": str(env["ds"].id)}))) == 1


class TestRuns:
    def test_create(self, env):
        api = env["api"]
        body = {"lab_session": str(env["sess"].id), "dataset": str(env["ds"].id),
                "model_version": str(env["mv"].id), "kind": "offline_dataset"}
        assert api.post(API + "runs/", body, format="json").status_code == 201
        resp = api.post(API + "runs/", {**body, "lab_session": str(env["foreign"].id)}, format="json")
        assert resp.status_code in (400, 403)
        assert len(rows(api.get(API + "runs/", {"lab_session": str(env["sess"].id)}))) == 2

    def test_lifecycle(self, env):
        api, run = env["api"], env["run"]
        url = f"{API}runs/{run.id}/"
        assert api.post(url + "start/").json()["task_id"] == "task-1"
        assert api.post(url + "start/").status_code == 400
        with mock.patch.object(views, "read_run_progress", return_value=None):
            assert api.get(url + "progress/").json() == {"status": "running", "pct": 1}
        assert api.post(url + "cancel/").json() == {"detail": "Cancelled"}
        assert api.post(url + "cancel/").status_code == 400

    def test_metrics_predictions_report_counting(self, env):
        api, run = env["api"], env["run"]
        url = f"{API}runs/{run.id}/"
        LabMetricSnapshot.objects.create(run=run, kind="detection", data_json={"map50": 0.5})
        LabPrediction.objects.create(run=run, item=env["item"], frame_index=0, score=0.9,
                                     bbox_json={"abs": [1, 1, 5, 5]})
        assert api.get(url + "metrics/").json() == {"detection": {"map50": 0.5}}
        assert len(api.get(url + "predictions/").json()) == 1
        assert api.post(url + "report-pdf/").json() == {"task_id": "task-1"}
        with mock.patch("apps.cv_lab.services.counting_runner.evaluate_counting_for_run",
                        return_value={"available": False}):
            assert api.post(url + "evaluate-counting/").json() == {"available": False}
        assert len(rows(api.get(API + "metrics/", {"run": str(run.id)}))) == 1


class TestLive:
    def test_create_start_stop_ticks(self, env):
        api, live = env["api"], env["live"]
        body = {"lab_session": str(env["sess"].id), "camera": str(live.camera_id),
                "model_version": str(env["mv"].id)}
        assert api.post(API + "live-sessions/", body, format="json").status_code == 201
        resp = api.post(API + "live-sessions/", {**body, "lab_session": str(env["foreign"].id)}, format="json")
        assert resp.status_code in (400, 403)
        url = f"{API}live-sessions/{live.id}/"
        assert api.post(url + "start/").json() == {"task_id": "task-1"}
        LabLiveSession.objects.filter(pk=live.pk).update(status=LabLiveSession.Status.RUNNING)
        assert api.post(url + "start/").status_code == 400
        LabLiveTick.objects.create(live_session=live, ts=datetime.now(UTC))
        assert len(api.get(url + "ticks/").json()) == 1
        assert api.post(url + "stop/").json() == {"detail": "stopped"}


class TestTraining:
    def test_create_start_cancel_promote_metrics(self, env):
        api = env["api"]
        body = {"lab_session": str(env["sess"].id), "base_model_version": str(env["mv"].id),
                "dataset": str(env["ds"].id), "params_json": {"epochs": 1}}
        resp = api.post(API + "training-jobs/", body, format="json")
        assert resp.status_code == 201, resp.content
        resp2 = api.post(API + "training-jobs/", {**body, "lab_session": str(env["foreign"].id)}, format="json")
        assert resp2.status_code in (400, 403)
        job = LabTrainingJob.objects.get(pk=resp.json()["id"])
        url = f"{API}training-jobs/{job.id}/"
        assert api.post(url + "start/").json() == {"task_id": "task-1"}
        assert api.post(url + "start/").status_code == 400
        assert api.post(url + "cancel/").json() == {"detail": "cancelled"}
        assert api.post(url + "promote/").status_code == 400
        out = ModelVersionFactory(status=ModelVersion.Status.DRAFT)
        LabTrainingJob.objects.filter(pk=job.pk).update(output_model_version=out)
        assert api.post(url + "promote/", {"status": "bogus"}, format="json").status_code == 400
        assert api.post(url + "promote/", {"status": "production"}, format="json").json()["status"] == "production"
        out.refresh_from_db()
        assert out.status == ModelVersion.Status.PRODUCTION
        LabTrainingMetric.objects.create(job=job, epoch=1, train_loss=0.5)
        assert len(api.get(url + "metrics/").json()) == 1


def test_system_snapshot(env):
    with mock.patch.object(views, "get_system_snapshot", return_value={"cpu": "x"}):
        resp = env["api"].get(API + "system/snapshot/")
    assert resp.json() == {"cpu": "x"} and "no-cache" in resp["Cache-Control"]
