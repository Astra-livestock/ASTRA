"""
API apps.cv: подсчёт (запуск, корректировка, события), оценка состояния,
загрузка видео (создание, запуск, отмена, прогресс, demo, live-кадр, удаление)
и спорные кадры.
"""
import json
import uuid
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras import services as cam_services
from apps.cameras.models import CameraDevice, Capture
from apps.core.tests.factories import AnimalFactory, SpeciesFactory
from apps.cv import video_processing as vp
from apps.cv.models import (
    CountingEvent,
    CountingSession,
    DifficultFrame,
    HealthAssessment,
    ModelVersion,
    UploadedVideo,
)
from apps.cv.tests.test_cov_services_units import FakePipeline

pytestmark = pytest.mark.django_db
VIDEOS = "/api/uploaded-videos/"


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    return tmp_path / "media"


@pytest.fixture
def tenant():
    return TenantFactory()


@pytest.fixture
def admin(tenant):
    return UserFactory(role="admin", tenant=tenant)


@pytest.fixture
def api(admin):
    c = APIClient()
    c.force_authenticate(admin)
    return c


@pytest.fixture
def model():
    return ModelVersion.objects.create(name="m", version="1", task="counting", framework="heuristic",
                                       is_baseline=True)


@pytest.fixture
def camera(tenant):
    return CameraDevice.objects.create(tenant=tenant, name="Mock", kind=CameraDevice.Kind.MOCK,
                                       status=CameraDevice.Status.ONLINE)


def _counting(tenant, camera, **kw):
    return CountingSession.objects.create(tenant=tenant, camera=camera, species=SpeciesFactory(),
                                          zone_config={"line": [[0, 10], [100, 10]]}, **kw)


def _video(tenant, **kw):
    return UploadedVideo.objects.create(tenant=tenant, original_name="v.mp4", size_bytes=10, **kw)


class TestCountingAPI:
    def test_run_correct_and_events(self, api, tenant, camera, admin, model):
        s = cam_services.start_session(tenant=tenant, camera=camera, operator=admin)
        cam_services.capture_rgb_for_session(session=s)
        cs = _counting(tenant, camera, camera_session=s)
        url = f"/api/counting-sessions/{cs.id}/"
        with mock.patch("apps.cv.services.CountingPipeline", FakePipeline):
            resp = api.post(url + "run/", {"model_version_id": str(model.id)}, format="json")
        assert resp.status_code == 200, resp.content
        event = CountingEvent.objects.filter(session=cs).first()
        resp = api.post(url + "correct/", {"after_count_in": 2, "after_count_out": 0, "reason": "missed",
                                           "target_event_id": str(event.id)}, format="json")
        assert resp.status_code == 201, resp.content
        assert len(api.get(url + "events/").json()) == 1

    def test_correct_unknown_event(self, api, tenant, camera):
        cs = _counting(tenant, camera)
        resp = api.post(f"/api/counting-sessions/{cs.id}/correct/",
                        {"after_count_in": 1, "after_count_out": 0, "reason": "other",
                         "target_event_id": str(uuid.uuid4())}, format="json")
        assert resp.status_code == 404


class TestHealthAPI:
    def test_filters_and_score_with_model(self, api, tenant, camera, admin, model):
        s = cam_services.start_session(tenant=tenant, camera=camera, operator=admin)
        cam_services.capture_rgb_for_session(session=s)
        capture = Capture.objects.filter(session=s).first()
        species = SpeciesFactory(code="sheep")
        animal = AnimalFactory(tenant=tenant, species=species)
        resp = api.post("/api/health-assessments/score/", {
            "capture_id": str(capture.id), "species_id": str(species.id), "animal_id": str(animal.id),
            "model_version_id": str(model.id)}, format="json")
        assert resp.status_code == 201, resp.content
        listed = api.get("/api/health-assessments/", {"animal": str(animal.id), "species": str(species.id),
                                                      "effective": "0"}).json()
        rows = listed["results"] if isinstance(listed, dict) else listed
        assert len(rows) == HealthAssessment.objects.filter(tenant=tenant).count() == 1
        assert api.get("/api/inference-runs/").status_code == 200


class TestUploadCreate:
    def _post(self, api, name="clip.mp4", **data):
        return api.post(VIDEOS, {"file": SimpleUploadedFile(name, b"\x00" * 64, content_type="video/mp4"),
                                 **data}, format="multipart")

    def test_created_with_species_and_model(self, api, model):
        species = SpeciesFactory()
        with mock.patch.object(vp, "validate_video_file", return_value=("video/mp4", "a" * 64)):
            resp = self._post(api, species_id=str(species.id), model_version_id=str(model.id))
        assert resp.status_code == 201, resp.content
        uv = UploadedVideo.objects.get()
        assert uv.sha256 == "a" * 64 and uv.species == species and uv.model_version == model

    def test_invalid_file_is_removed(self, api):
        with mock.patch.object(vp, "validate_video_file", side_effect=ValueError("не видео")):
            resp = self._post(api)
        assert resp.status_code == 400
        assert not UploadedVideo.objects.exists()

    def test_too_large(self, api, settings):
        settings.CV_VIDEO_MAX_SIZE_MB = 0
        assert self._post(api).status_code == 413

    def test_without_tenant(self, db):
        c = APIClient()
        c.force_authenticate(UserFactory(role="admin", tenant=None))
        resp = c.post(VIDEOS, {"file": SimpleUploadedFile("a.mp4", b"x")}, format="multipart")
        assert resp.status_code == 403
        assert c.post(VIDEOS + "from-demo/", {"demo_id": "x"}).status_code == 403
        for path in ("difficult-frames", "inference-runs", "counting-sessions", "health-assessments",
                     "uploaded-videos"):
            assert c.get(f"/api/{path}/").status_code == 200


class TestUploadLifecycle:
    def test_start_queue_and_errors(self, api, tenant):
        uv = _video(tenant)
        url = f"{VIDEOS}{uv.id}/start/"
        with mock.patch("apps.cv.tasks.process_uploaded_video_task.delay",
                        return_value=mock.Mock(id="task-1")):
            assert api.post(url, {"render_overlay": "true"}).status_code == 202
        uv.refresh_from_db()
        assert uv.celery_task_id == "task-1"
        with mock.patch("apps.cv.tasks.process_uploaded_video_task.delay", side_effect=RuntimeError("broker")):
            assert api.post(url).status_code == 503
        UploadedVideo.objects.filter(pk=uv.pk).update(status=UploadedVideo.Status.COMPLETED)
        assert api.post(url).status_code == 409

    def test_start_and_demo_accept_json(self, api, tenant):
        """Страница загрузки шлёт JSON: раньше viewset понимал только multipart (415)."""
        uv = _video(tenant)
        with mock.patch("apps.cv.tasks.process_uploaded_video_task.delay",
                        return_value=mock.Mock(id="task-2")) as delay:
            resp = api.post(f"{VIDEOS}{uv.id}/start/", {"render_overlay": True}, format="json")
        assert resp.status_code == 202
        assert delay.call_args.kwargs["render_overlay"] is True
        assert api.post(VIDEOS + "from-demo/", {"demo_id": "нет-такого"}, format="json").status_code != 415

    def test_cancel(self, api, tenant):
        uv = _video(tenant)
        url = f"{VIDEOS}{uv.id}/cancel/"
        assert api.post(url).status_code == 200
        uv.refresh_from_db()
        assert uv.status == UploadedVideo.Status.CANCELLED
        assert api.post(url).status_code == 409

    def test_progress(self, api, tenant, settings):
        uv = _video(tenant)
        vp.report_progress(uv.id, pct=40, stage="infer", extra={"count_in": 3, "recent_events": [1]})
        data = api.get(f"{VIDEOS}{uv.id}/progress/").json()
        assert data["count_in"] == 3 and data["live_preview_url"].endswith("latest.jpg")
        settings.MEDIA_URL = 123  # не строка — URL превью не строится
        assert api.get(f"{VIDEOS}{uv.id}/progress/").json()["live_preview_url"] == ""

    def test_latest_frame(self, api, tenant, media):
        uv = _video(tenant)
        url = f"{VIDEOS}{uv.id}/latest-frame/"
        assert api.get(url).status_code == 404
        frame = media / "cv_live" / str(uv.id) / "latest.jpg"
        frame.parent.mkdir(parents=True)
        frame.write_bytes(b"\xff\xd8jpeg")
        resp = api.get(url)
        assert resp.status_code == 200 and resp["Cache-Control"].startswith("no-cache")
        assert b"".join(resp.streaming_content).endswith(b"jpeg")
        with mock.patch("apps.cv.views.open", side_effect=OSError("busy"), create=True):
            assert api.get(url).status_code == 503

    def test_events(self, api, tenant, camera):
        uv = _video(tenant)
        assert api.get(f"{VIDEOS}{uv.id}/events/").json() == []
        cs = _counting(tenant, camera)
        CountingEvent.objects.create(tenant=tenant, session=cs, direction="in", track_id="t1",
                                     occurred_at=cs.created_at, confidence=0.9)
        UploadedVideo.objects.filter(pk=uv.pk).update(counting_session=cs)
        assert len(api.get(f"{VIDEOS}{uv.id}/events/").json()) == 1

    def test_destroy(self, api, tenant):
        uv = _video(tenant)
        uv.file.save("v.mp4", SimpleUploadedFile("v.mp4", b"x"), save=True)
        viewer = UserFactory(role="owner", tenant=tenant)  # cv:write есть, но удаляет только admin
        c = APIClient()
        c.force_authenticate(viewer)
        assert c.delete(f"{VIDEOS}{uv.id}/").status_code == 403
        assert api.delete(f"{VIDEOS}{uv.id}/").status_code == 204
        assert not UploadedVideo.objects.exists()


class TestFromDemo:
    URL = VIDEOS + "from-demo/"

    @pytest.fixture
    def base(self, settings, tmp_path):
        settings.BASE_DIR = tmp_path
        return tmp_path

    def _manifest(self, base, items):
        d = base / "data" / "demo_videos"
        d.mkdir(parents=True, exist_ok=True)
        (d / "demo_dataset_manifest.json").write_text(json.dumps({"real_videos": items}), encoding="utf-8")
        return d

    def test_bad_ids(self, api, base):
        assert api.post(self.URL, {"demo_id": "../etc"}).status_code == 400
        assert api.post(self.URL, {}).status_code == 400
        assert api.post(self.URL, {"demo_id": "missing"}).status_code == 404

    def test_from_manifest(self, api, base):
        d = self._manifest(base, [{"id": "other"},
                                  {"id": "real1", "relative_path": "real1.mp4", "recommended_mode": "bogus"}])
        (d / "real1.mp4").write_bytes(b"\x00" * 32)
        with mock.patch.object(vp, "validate_video_file", return_value=("video/mp4", "b" * 64)):
            resp = api.post(self.URL, {"demo_id": "real1"})
        assert resp.status_code == 201, resp.content
        uv = UploadedVideo.objects.get()
        assert uv.mode == UploadedVideo.Mode.FAST and uv.sha256 == "b" * 64

    def test_manifest_entry_without_file_and_broken_manifest(self, api, base):
        self._manifest(base, [{"id": "real1", "relative_path": "nope.mp4"}])
        assert api.post(self.URL, {"demo_id": "real1"}).status_code == 404
        (base / "data" / "demo_videos" / "demo_dataset_manifest.json").write_text("{broken", encoding="utf-8")
        assert api.post(self.URL, {"demo_id": "real1"}).status_code == 404

    def test_synthetic_fallback(self, api, base, media):
        synth = media / "cv_demo" / "synth_gate.mp4"
        synth.parent.mkdir(parents=True)
        synth.write_bytes(b"\x00" * 16)
        with mock.patch.object(vp, "validate_video_file", side_effect=ValueError("magic")):
            resp = api.post(self.URL, {"demo_id": "synth_gate"})
        assert resp.status_code == 201, resp.content
        assert UploadedVideo.objects.get().zone_config["line"]
        with mock.patch.object(UploadedVideo, "save", side_effect=OSError("disk full")):
            assert api.post(self.URL, {"demo_id": "synth_gate"}).status_code == 500


class TestDifficultFramesAPI:
    def test_filters_and_mark_reviewed(self, api, tenant):
        df = DifficultFrame.objects.create(tenant=tenant, frame_index=1, timestamp_sec=0.1,
                                           reason="low_confidence", notes="было")
        DifficultFrame.objects.create(tenant=tenant, frame_index=2, timestamp_sec=0.2, reason="other",
                                      is_reviewed=True)
        url = "/api/difficult-frames/"

        def ids(params):
            data = api.get(url, params).json()
            return [r["id"] for r in (data["results"] if isinstance(data, dict) else data)]

        assert ids({"reason": "low_confidence"}) == [str(df.id)]
        assert ids({"reviewed": "false"}) == [str(df.id)]
        assert len(ids({"reviewed": "1"})) == 1
        resp = api.post(f"{url}{df.id}/mark-reviewed/", {"notes": "проверено"}, format="json")
        assert resp.status_code == 200
        df.refresh_from_db()
        assert df.is_reviewed and df.notes == "было\nпроверено"
