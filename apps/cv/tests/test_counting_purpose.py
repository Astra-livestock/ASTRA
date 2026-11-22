"""
Цель подсчёта: пересчёт всей группы сверяется с поголовьем по учёту, перемещение
части животных — только с ожидаемым числом оператора, без снимка реестра.
"""
from unittest import mock

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras.models import CameraDevice
from apps.core.tests.factories import AnimalFactory, HousingGroupFactory, SpeciesFactory
from apps.cv import services
from apps.cv.models import CountingSession, HeadcountReconciliation, UploadedVideo
from apps.cv.pipelines import counting
from apps.cv.tests.test_cov_process_video import BrightBlobDetector, _uploaded, clip, media  # noqa: F401
from apps.cv.tests.test_reconciliation import _api
from apps.notifications.models import Notification

pytestmark = pytest.mark.django_db
MOVEMENT = CountingSession.Purpose.MOVEMENT


@pytest.fixture
def tenant():
    return TenantFactory()


@pytest.fixture
def zootech(tenant):
    return UserFactory(tenant=tenant, role="zootech")


@pytest.fixture
def group(tenant):
    g = HousingGroupFactory(tenant=tenant, species=SpeciesFactory())
    for _ in range(20):
        AnimalFactory(tenant=tenant, species=g.species, current_group=g)
    return g


def _session(tenant, group, operator, raw_in=5, raw_out=0, **kw):
    camera = CameraDevice.objects.create(tenant=tenant, name="Gate", kind=CameraDevice.Kind.MOCK)
    return CountingSession.objects.create(
        tenant=tenant, camera=camera, species=group.species, operator=operator, target_group=group,
        status=CountingSession.Status.AWAITING_REVIEW, raw_count_in=raw_in, raw_count_out=raw_out, **kw,
    )


class TestReconciliationScope:
    def test_full_recount_is_default_and_reconciled(self, tenant, group, zootech):
        cs = _session(tenant, group, zootech)
        assert cs.purpose == CountingSession.Purpose.FULL_RECOUNT
        services.confirm_counting_session(counting_session=cs, user=zootech)
        cs.refresh_from_db()
        assert cs.reconciliation.discrepancy == -15
        assert cs.is_confirmed and cs.expected_difference is None

    def test_movement_is_not_reconciled_with_herd(self, tenant, group, zootech):
        cs = _session(tenant, group, zootech, raw_in=5, purpose=MOVEMENT, expected_count=5)
        services.confirm_counting_session(counting_session=cs, user=zootech)
        assert not HeadcountReconciliation.objects.exists()
        assert not Notification.objects.filter(notification_type="count_discrepancy").exists()
        cs.refresh_from_db()
        assert cs.expected_difference == 0

    def test_expected_difference(self, tenant, group, zootech):
        out = _session(tenant, group, zootech, raw_in=0, raw_out=4, purpose=MOVEMENT, expected_count=6,
                       direction=CountingSession.Direction.OUT_OF_PEN)
        assert out.expected_difference is None  # ещё не подтверждено
        services.confirm_counting_session(counting_session=out, user=zootech)
        out.refresh_from_db()
        assert (out.observed_count, out.expected_difference) == (4, -2)
        free = _session(tenant, group, zootech, purpose=MOVEMENT)
        services.confirm_counting_session(counting_session=free, user=zootech)
        free.refresh_from_db()
        assert free.expected_difference is None


class TestApi:
    def test_create_movement_and_validation(self, tenant, group):
        api = _api(UserFactory(tenant=tenant, role="admin"))
        camera = CameraDevice.objects.create(tenant=tenant, name="Gate", kind=CameraDevice.Kind.MOCK)
        base = {"camera": str(camera.id), "species": str(group.species_id), "target_group": str(group.id)}
        r = api.post("/api/counting-sessions/", {**base, "expected_count": 3}, format="json")
        assert r.status_code == 400 and "expected_count" in r.json()
        r = api.post("/api/counting-sessions/", {**base, "purpose": "movement", "expected_count": 3}, format="json")
        assert r.status_code == 201, r.content
        data = r.json()
        assert (data["purpose"], data["expected_count"], data["expected_difference"]) == ("movement", 3, None)
        r = api.patch(f"/api/counting-sessions/{data['id']}/", {"expected_count": 4}, format="json")
        assert r.status_code == 200 and r.json()["expected_count"] == 4

    def test_upload_passes_purpose_to_session(self, tenant, group, media, clip):  # noqa: F811
        from django.core.files.uploadedfile import SimpleUploadedFile

        from apps.cv import video_processing as vp

        api = _api(UserFactory(tenant=tenant, role="admin"))

        def post(**extra):
            return api.post(reverse("uploaded-video-list"), {
                "file": SimpleUploadedFile("clip.mp4", b"\x00" * 64, content_type="video/mp4"), **extra,
            }, format="multipart")

        with mock.patch.object(vp, "validate_video_file", return_value=("video/mp4", "b" * 64)):
            assert post(expected_count="3").status_code == 400
            resp = post(purpose="movement", expected_count="3", target_group_id=str(group.id))
        assert resp.status_code == 201, resp.content
        assert (resp.json()["purpose"], resp.json()["expected_count"]) == ("movement", 3)

        CameraDevice.objects.create(tenant=tenant, name="Cam", kind=CameraDevice.Kind.MOCK)
        uv = _uploaded(tenant, media, clip, frame_skip=2, target_group=group, purpose=MOVEMENT, expected_count=1)
        with mock.patch.object(counting, "get_detector", return_value=BrightBlobDetector()):
            uv = services.process_uploaded_video(uploaded_video_id=uv.id)
        assert uv.status == UploadedVideo.Status.COMPLETED, uv.error_message
        assert (uv.counting_session.purpose, uv.counting_session.expected_count) == (MOVEMENT, 1)


class TestPages:
    def test_detail_shows_purpose_and_difference(self, tenant, group, zootech):
        cs = _session(tenant, group, zootech, raw_in=4, purpose=MOVEMENT, expected_count=6)
        client = Client()
        client.force_login(zootech)
        url = reverse("cv:counting_detail", args=[cs.pk])
        html = client.get(url).content.decode()
        assert "Перемещение части животных" in html and "ожидалось 6" in html
        assert "будет сверен с поголовьем" not in html
        services.confirm_counting_session(counting_session=cs, user=zootech)
        assert "разница -2" in client.get(url).content.decode()
        cs.expected_count = 4
        cs.save(update_fields=["expected_count"])
        assert "совпало с ожидаемым (4)" in client.get(url).content.decode()

    def test_forms_offer_purpose(self, tenant, zootech):
        client = Client()
        client.force_login(UserFactory(tenant=tenant, role="admin"))
        for name in ("cv:counting", "cv:video_upload"):
            html = client.get(reverse(name)).content.decode()
            assert 'name="purpose"' in html and 'name="expected_count"' in html
