"""Веб-страницы CV: подсчёт, оценка состояния, история, загрузка видео, спорные кадры."""
import json

import pytest
from django.urls import reverse

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras.models import CameraDevice
from apps.core.tests.factories import SpeciesFactory
from apps.cv.models import CountingSession, DifficultFrame, UploadedVideo


@pytest.fixture
def tenant(db):
    return TenantFactory()


@pytest.fixture
def camera(tenant):
    return CameraDevice.objects.create(tenant=tenant, name="Cam", kind=CameraDevice.Kind.MOCK)


@pytest.fixture
def user_client(client, tenant):
    client.force_login(UserFactory(role="zootech", tenant=tenant))
    return client


@pytest.fixture
def no_tenant(client, db):
    client.force_login(UserFactory(role="admin", tenant=None))
    return client


@pytest.fixture
def foreign_tenant(db):
    return TenantFactory()


@pytest.mark.django_db
class TestCvPages:
    def test_lists(self, user_client, tenant, camera):
        for name in ("counting", "health", "history", "video_upload", "difficult_frames"):
            assert user_client.get(reverse(f"cv:{name}")).status_code == 200, name

    def test_pages_without_tenant(self, no_tenant):
        assert no_tenant.get(reverse("cv:health")).status_code == 200
        assert no_tenant.get(reverse("cv:history")).context["runs"] == []
        assert no_tenant.get(reverse("cv:difficult_frames")).context["frames"] == []
        assert no_tenant.get(reverse("cv:video_upload")).context["videos"] == []

    def test_counting_detail_access(self, user_client, tenant, camera, foreign_tenant):
        own = CountingSession.objects.create(tenant=tenant, camera=camera, species=SpeciesFactory())
        assert user_client.get(reverse("cv:counting_detail", args=[own.pk])).status_code == 200
        other_cam = CameraDevice.objects.create(tenant=foreign_tenant, name="X", kind=CameraDevice.Kind.MOCK)
        other = CountingSession.objects.create(tenant=foreign_tenant, camera=other_cam,
                                       species=SpeciesFactory())
        assert user_client.get(reverse("cv:counting_detail", args=[other.pk])).status_code == 403
        missing = reverse("cv:counting_detail", args=["00000000-0000-0000-0000-000000000000"])
        assert user_client.get(missing).status_code == 404

    def test_video_processing_access(self, user_client, tenant, camera, foreign_tenant):
        session = CountingSession.objects.create(tenant=tenant, camera=camera, species=SpeciesFactory())
        video = UploadedVideo.objects.create(tenant=tenant, original_name="a.mp4", size_bytes=1,
                                             counting_session=session, file="cv_uploaded_videos/a.mp4")
        assert user_client.get(reverse("cv:video_processing", args=[video.pk])).status_code == 200
        other = UploadedVideo.objects.create(tenant=foreign_tenant, original_name="b.mp4", size_bytes=1)
        assert user_client.get(reverse("cv:video_processing", args=[other.pk])).status_code == 403
        missing = reverse("cv:video_processing", args=["00000000-0000-0000-0000-000000000000"])
        assert user_client.get(missing).status_code == 404

    def test_result_links_are_absolute(self, user_client, tenant):
        """Ссылки на CSV и видео с разметкой ведут в /media/, а не относительно страницы."""
        video = UploadedVideo.objects.create(tenant=tenant, original_name="a.mp4", size_bytes=1,
                                             file="cv_uploaded_videos/a.mp4",
                                             report_csv_path="cv_reports/x/events.csv",
                                             overlay_video_path="cv_reports/x/overlay.mp4")
        html = user_client.get(reverse("cv:video_processing", args=[video.pk])).content.decode()
        assert 'href="/media/cv_reports/x/events.csv"' in html
        assert 'href="/media/cv_reports/x/overlay.mp4"' in html

    def test_difficult_frames_filters(self, user_client, tenant):
        DifficultFrame.objects.create(tenant=tenant, reason=DifficultFrame.Reason.LOW_CONFIDENCE,
                                      frame_index=1)
        resp = user_client.get(reverse("cv:difficult_frames"),
                               {"reason": DifficultFrame.Reason.LOW_CONFIDENCE, "unreviewed": "1"})
        assert len(resp.context["frames"]) == 1

    def test_demo_dataset_manifest(self, user_client, settings, tmp_path):
        demo = tmp_path / "data" / "demo_videos"
        demo.mkdir(parents=True)
        (demo / "real.mp4").write_bytes(b"0")
        (demo / "demo_dataset_manifest.json").write_text(json.dumps({
            "real_videos": [{"id": "r1", "relative_path": "real.mp4", "title": "Real"}],
            "synthetic_videos": [{"id": "s1", "title": "Synthetic"}],
        }), encoding="utf-8")
        settings.BASE_DIR = tmp_path
        settings.MEDIA_ROOT = tmp_path / "media"
        items = user_client.get(reverse("cv:video_upload")).context["demo_items"]
        assert [i["available"] for i in items] == [True, False]

    def test_demo_dataset_broken_manifest(self, user_client, settings, tmp_path):
        demo = tmp_path / "data" / "demo_videos"
        demo.mkdir(parents=True)
        (demo / "demo_dataset_manifest.json").write_text("{not json", encoding="utf-8")
        settings.BASE_DIR = tmp_path
        assert user_client.get(reverse("cv:video_upload")).context["demo_items"] == []
