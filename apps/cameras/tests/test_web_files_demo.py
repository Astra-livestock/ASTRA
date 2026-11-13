"""Веб-страницы камер: списки, demo-камера, детали сессий и записей, раздача файлов."""
import json
from pathlib import Path

import pytest
from django.urls import reverse

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras import services
from apps.cameras.models import CameraDevice, RecordingSession

ZERO = "00000000-0000-0000-0000-000000000000"


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    Path(settings.MEDIA_ROOT).mkdir()
    return Path(settings.MEDIA_ROOT)


@pytest.fixture
def tenant(db):
    return TenantFactory()


@pytest.fixture
def user(tenant):
    return UserFactory(role="admin", tenant=tenant)


@pytest.fixture
def web(client, user):
    client.force_login(user)
    return client


@pytest.fixture
def camera(tenant):
    return CameraDevice.objects.create(tenant=tenant, name="Mock", kind=CameraDevice.Kind.MOCK,
                                       status=CameraDevice.Status.ONLINE)


@pytest.fixture
def session_with_files(tenant, camera, user):
    session = services.start_session(tenant=tenant, camera=camera, operator=user)
    capture = services.capture_rgb_for_session(session=session)
    cloud = services.capture_raw_point_cloud_for_session(session=session)
    return session, capture, cloud


@pytest.fixture
def foreign_client(client, db):
    def make():
        client.force_login(UserFactory(role="admin", tenant=TenantFactory()))
        return client
    return make


@pytest.mark.django_db
class TestCameraPages:
    def test_list_pages(self, web, camera):
        for name in ("list", "capture", "multi", "recordings", "models", "point_clouds"):
            assert web.get(reverse(f"cameras:{name}")).status_code == 200, name

    def test_pages_without_tenant(self, client, db):
        client.force_login(UserFactory(role="admin", tenant=None))
        assert client.get(reverse("cameras:point_clouds")).status_code == 200
        assert client.get(reverse("cameras:multi")).context["cameras"] == []
        assert client.post(reverse("cameras:ensure_demo")).status_code == 403

    def test_session_detail_and_files(self, web, session_with_files):
        session, capture, cloud = session_with_files
        assert web.get(reverse("cameras:session_detail", args=[session.pk])).status_code == 200
        resp = web.get(reverse("cameras:capture_file", args=[capture.pk]))
        assert resp.status_code == 200 and resp["Content-Type"] == capture.mime_type
        resp = web.get(reverse("cameras:point_cloud_file", args=[cloud.pk]))
        assert resp.status_code == 200
        assert web.get(reverse("cameras:point_clouds")).status_code == 200

    def test_files_missing_on_disk(self, web, session_with_files, media):
        _, capture, cloud = session_with_files
        for p in media.rglob("*"):
            if p.is_file():
                p.unlink()
        assert web.get(reverse("cameras:capture_file", args=[capture.pk])).status_code == 404
        assert web.get(reverse("cameras:point_cloud_file", args=[cloud.pk])).status_code == 404

    def test_not_found(self, web):
        for name in ("capture_file", "point_cloud_file", "recording_detail", "session_detail"):
            assert web.get(reverse(f"cameras:{name}", args=[ZERO])).status_code == 404, name

    def test_foreign_tenant_is_denied(self, session_with_files, foreign_client, tenant, camera):
        session, capture, cloud = session_with_files
        rec = RecordingSession.objects.create(tenant=tenant, camera=camera)
        c = foreign_client()
        assert c.get(reverse("cameras:session_detail", args=[session.pk])).status_code == 403
        assert c.get(reverse("cameras:recording_detail", args=[rec.pk])).status_code == 403
        assert c.get(reverse("cameras:capture_file", args=[capture.pk])).status_code == 403
        assert c.get(reverse("cameras:point_cloud_file", args=[cloud.pk])).status_code == 403

    def test_no_tenant_is_denied_files(self, session_with_files, client):
        _, capture, _ = session_with_files
        client.force_login(UserFactory(role="admin", tenant=None))
        assert client.get(reverse("cameras:capture_file", args=[capture.pk])).status_code == 403

    def test_recording_detail(self, web, tenant, camera):
        rec = RecordingSession.objects.create(tenant=tenant, camera=camera, storage_prefix="rec/x")
        assert web.get(reverse("cameras:recording_detail", args=[rec.pk])).status_code == 200

    def test_models_page_reads_manifest(self, web, settings, tmp_path):
        (tmp_path / "models").mkdir()
        (tmp_path / "models" / "manifest.json").write_text(json.dumps({"models": []}), encoding="utf-8")
        settings.BASE_DIR = tmp_path
        assert web.get(reverse("cameras:models")).context["manifest"] == {"models": []}
        (tmp_path / "models" / "manifest.json").write_text("{bad", encoding="utf-8")
        assert web.get(reverse("cameras:models")).context["manifest"] is None


@pytest.mark.django_db
class TestEnsureDemoCamera:
    def test_without_demo_video(self, web):
        resp = web.post(reverse("cameras:ensure_demo"))
        assert resp.status_code == 302
        assert not CameraDevice.objects.filter(kind=CameraDevice.Kind.VIDEO_FILE).exists()

    def test_without_media_root(self, web, settings):
        settings.MEDIA_ROOT = ""
        assert web.post(reverse("cameras:ensure_demo")).status_code == 302

    def test_create_then_update(self, web, media, tenant):
        (media / "cv_demo").mkdir()
        (media / "cv_demo" / "sample.avi").write_bytes(b"0")
        web.post(reverse("cameras:ensure_demo"))
        cam = CameraDevice.objects.get(tenant=tenant, kind=CameraDevice.Kind.VIDEO_FILE)
        assert cam.config_json["file_path"] == "cv_demo/sample.avi"

        cam.config_json = {"file_path": "old.mp4"}
        cam.kind = CameraDevice.Kind.MOCK
        cam.status = CameraDevice.Status.OFFLINE
        cam.save()
        web.post(reverse("cameras:ensure_demo"))
        cam.refresh_from_db()
        assert cam.kind == CameraDevice.Kind.VIDEO_FILE
        assert cam.status == CameraDevice.Status.ONLINE
        assert cam.config_json["file_path"] == "cv_demo/sample.avi"

        web.post(reverse("cameras:ensure_demo"))  # уже актуальна — без изменений
