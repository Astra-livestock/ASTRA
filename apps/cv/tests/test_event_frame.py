"""
Номер кадра и время в видео у события подсчёта: по ним проверяющий находит
пересечение в ролике (ссылка на видео с разметкой или на исходный файл).
"""
import csv
import shutil
from unittest import mock

import numpy as np
import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras.models import CameraDevice
from apps.core.tests.factories import SpeciesFactory
from apps.cv import services
from apps.cv.models import CountingEvent, CountingSession, UploadedVideo
from apps.cv.pipelines import counting
from apps.cv.pipelines.counting import Detection
from apps.cv.web_views import _review_video_url

cv2 = pytest.importorskip("cv2")
pytestmark = pytest.mark.django_db
W, H, FPS = 64, 48, 10.0


class BlobDetector:
    """Рамка вокруг пикселей ярче 128."""

    def detect(self, rgb):
        ys, xs = np.nonzero(rgb[:, :, 0] > 128)
        if len(xs) == 0:
            return []
        return [Detection(bbox=(int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())), score=0.9)]


@pytest.fixture
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    return tmp_path / "media"


@pytest.fixture
def tenant():
    return TenantFactory()


@pytest.fixture
def uploaded(tenant, media, tmp_path):
    clip = tmp_path / "walk.avi"
    writer = cv2.VideoWriter(str(clip), cv2.VideoWriter.fourcc(*"MJPG"), FPS, (W, H))
    for i in range(20):
        frame = np.zeros((H, W, 3), dtype=np.uint8)
        frame[18:30, 2 + i * 2:12 + i * 2] = 255
        writer.write(frame)
    writer.release()
    dest = media / "cv_uploaded_videos" / "walk.avi"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(clip, dest)
    CameraDevice.objects.create(tenant=tenant, name="Cam", kind=CameraDevice.Kind.MOCK)
    uv = UploadedVideo.objects.create(tenant=tenant, original_name="walk.avi", size_bytes=dest.stat().st_size,
                                      zone_config={"line": [[32, 0], [32, H - 1]]}, frame_skip=1)
    uv.file.name = "cv_uploaded_videos/walk.avi"
    uv.save(update_fields=["file"])
    return uv


def _process(uv, **kw):
    with mock.patch.object(counting, "get_detector", return_value=BlobDetector()):
        return services.process_uploaded_video(uploaded_video_id=uv.id, save_difficult_frames=False, **kw)


class TestVideoEvents:
    def test_events_carry_frame_and_video_time(self, uploaded, media):
        uv = _process(uploaded)
        assert uv.status == UploadedVideo.Status.COMPLETED, uv.error_message
        events = list(CountingEvent.objects.filter(session=uv.counting_session))
        assert events
        for ev in events:
            assert ev.frame_index is not None and 0 < ev.frame_index < 20
            assert ev.video_time_sec == pytest.approx(ev.frame_index / FPS, abs=1e-3)

        with open(media / uv.report_csv_path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f, delimiter=";"))
        assert [int(r["frame_index"]) for r in rows] == [ev.frame_index for ev in events]
        assert rows[0]["video_time_sec"] == f"{events[0].video_time_sec:.3f}"

    def test_frame_and_time_are_immutable(self, uploaded):
        uv = _process(uploaded)
        ev = CountingEvent.objects.filter(session=uv.counting_session).first()
        for field, value in (("frame_index", 999), ("video_time_sec", 99.0)):
            fresh = CountingEvent.objects.get(pk=ev.pk)
            setattr(fresh, field, value)
            with pytest.raises(ValueError, match=field):
                fresh.save()

    def test_csv_without_frame_fields(self, tenant, tmp_path):
        """События живого подсчёта без времени в видео: пустые ячейки, а не None."""
        from apps.cv.video_processing import write_events_csv

        cs = CountingSession.objects.create(
            tenant=tenant, camera=CameraDevice.objects.create(tenant=tenant, name="G", kind=CameraDevice.Kind.MOCK),
            species=SpeciesFactory(),
        )
        CountingEvent.objects.create(tenant=tenant, session=cs, direction="in", occurred_at="2026-11-20T10:00:00Z")
        path = tmp_path / "e.csv"
        write_events_csv(cs.events.all(), str(path))
        row = next(csv.DictReader(open(path, encoding="utf-8-sig", newline=""), delimiter=";"))
        assert row["frame_index"] == "" and row["video_time_sec"] == ""


class TestReviewVideoLink:
    def test_link_prefers_overlay_then_source_file(self, uploaded, settings):
        uv = _process(uploaded)
        cs = uv.counting_session
        assert _review_video_url(cs) == uv.file.url
        uv.overlay_video_path = "cv_reports/x/overlay.mp4"
        uv.save(update_fields=["overlay_video_path"])
        assert _review_video_url(cs) == f"{settings.MEDIA_URL}cv_reports/x/overlay.mp4"
        uv.overlay_video_path = ""
        uv.file.name = ""
        uv.save(update_fields=["overlay_video_path", "file"])
        assert _review_video_url(cs) == ""

    def test_no_uploaded_video(self, tenant):
        cs = CountingSession.objects.create(
            tenant=tenant, camera=CameraDevice.objects.create(tenant=tenant, name="G", kind=CameraDevice.Kind.MOCK),
            species=SpeciesFactory(),
        )
        assert _review_video_url(cs) == ""

    def test_detail_page_links_events_to_video_moment(self, uploaded, tenant):
        uv = _process(uploaded)
        ev = CountingEvent.objects.filter(session=uv.counting_session).first()
        client = Client()
        client.force_login(UserFactory(tenant=tenant, role="admin"))
        html = client.get(reverse("cv:counting_detail", args=[uv.counting_session.pk])).content.decode()
        assert f'{uv.file.url}#t={ev.video_time_sec:.2f}' in html
        assert f">{ev.frame_index}<" in html

    def test_api_returns_frame_and_time(self, uploaded, tenant):
        from rest_framework.test import APIClient

        from apps.accounts.tests.tokens import bearer_token

        uv = _process(uploaded)
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {bearer_token(UserFactory(tenant=tenant, role='admin'))}")
        data = api.get(f"/api/counting-sessions/{uv.counting_session.pk}/events/").json()
        assert data and all(e["frame_index"] is not None and e["video_time_sec"] is not None for e in data)
