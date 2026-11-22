"""Сверка подтверждённого подсчёта камерой с поголовьем группы по учёту."""
import uuid
from unittest import mock

import pytest
from django.test import Client
from django.urls import reverse
from rest_framework.test import APIClient

from apps.accounts.models import UserActionLog
from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras.models import CameraDevice
from apps.core.models import Animal
from apps.core.tests.factories import AnimalFactory, HousingGroupFactory, SpeciesFactory
from apps.cv import services
from apps.cv.models import CountingCorrection, CountingSession, HeadcountReconciliation, UploadedVideo
from apps.cv.pipelines import counting
from apps.cv.tests.test_cov_process_video import BrightBlobDetector, _uploaded, clip, media  # noqa: F401
from apps.events.tests.factories import CullingDecisionFactory, TransferRecordFactory
from apps.notifications.models import Notification

pytestmark = pytest.mark.django_db


@pytest.fixture
def tenant():
    return TenantFactory()


@pytest.fixture
def zootech(tenant):
    return UserFactory(tenant=tenant, role="zootech")


@pytest.fixture
def group(tenant):
    return HousingGroupFactory(tenant=tenant, species=SpeciesFactory())


@pytest.fixture
def herd(tenant, group):
    """В группе по учёту 5 животных: 3 здоровых, больное, на карантине; выбывшее не считается."""
    animals = [AnimalFactory(tenant=tenant, species=group.species, current_group=group) for _ in range(3)]
    animals.append(AnimalFactory(tenant=tenant, species=group.species, current_group=group, status=Animal.Status.SICK))
    animals.append(AnimalFactory(tenant=tenant, species=group.species, current_group=group,
                                 status=Animal.Status.QUARANTINE))
    AnimalFactory(tenant=tenant, species=group.species, current_group=group, status=Animal.Status.CULLED)
    return animals


def _session(tenant, group, operator, raw_in=5, raw_out=0, direction=CountingSession.Direction.INTO_PEN):
    camera = CameraDevice.objects.create(tenant=tenant, name="Gate", kind=CameraDevice.Kind.MOCK)
    return CountingSession.objects.create(
        tenant=tenant, camera=camera, species=group.species, operator=operator, target_group=group,
        direction=direction, status=CountingSession.Status.AWAITING_REVIEW,
        raw_count_in=raw_in, raw_count_out=raw_out,
    )


def _api(user):
    from apps.accounts.tests.tokens import bearer_token

    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {bearer_token(user)}")
    return c


def _open_recon(tenant, group, zootech, herd, raw_in=7):
    cs = _session(tenant, group, zootech, raw_in=raw_in)
    services.confirm_counting_session(counting_session=cs, user=zootech)
    return cs.reconciliation


class TestCreation:
    def test_match_stores_registry_snapshot(self, tenant, group, zootech, herd):
        cs = _session(tenant, group, zootech, raw_in=6, raw_out=1)
        services.confirm_counting_session(counting_session=cs, user=zootech)
        recon = HeadcountReconciliation.objects.get(session=cs)
        assert (recon.observed_count, recon.expected_count, recon.discrepancy) == (5, 5, 0)
        assert recon.status == HeadcountReconciliation.Status.MATCHED
        assert {a["inventory_number"] for a in recon.registry_snapshot} == {a.inventory_number for a in herd}
        assert not Notification.objects.filter(notification_type="count_discrepancy").exists()

    def test_discrepancy_notifies_responsible_roles(self, tenant, group, zootech, herd):
        owner = UserFactory(tenant=tenant, role="owner")
        vet = UserFactory(tenant=tenant, role="vet")
        UserFactory(tenant=TenantFactory(), role="admin")
        recon = _open_recon(tenant, group, zootech, herd)
        assert recon.status == HeadcountReconciliation.Status.OPEN
        assert recon.discrepancy == 2
        notified = set(Notification.objects.filter(notification_type="count_discrepancy").values_list("user", flat=True))
        assert notified == {owner.id, zootech.id}
        assert vet.id not in notified
        note = Notification.objects.filter(user=owner).get()
        assert group.name in note.title
        assert note.title_en.startswith("Camera count")
        assert str(note.object_id) == str(recon.id)

    def test_out_of_pen_compares_outgoing(self, tenant, group, zootech, herd):
        cs = _session(tenant, group, zootech, raw_in=0, raw_out=5, direction=CountingSession.Direction.OUT_OF_PEN)
        services.confirm_counting_session(counting_session=cs, user=zootech)
        assert cs.reconciliation.status == HeadcountReconciliation.Status.MATCHED

    def test_reject_and_no_group_create_nothing(self, tenant, group, zootech, herd):
        cs = _session(tenant, group, zootech)
        services.reject_counting_session(counting_session=cs, user=zootech, note="не тот загон")
        free = _session(tenant, group, zootech)
        free.target_group = None
        free.save()
        services.confirm_counting_session(counting_session=free, user=zootech)
        assert HeadcountReconciliation.objects.count() == 0

    def test_recorrection_recalculates_and_reopens(self, tenant, group, zootech, herd):
        recon = _open_recon(tenant, group, zootech, herd)
        services.resolve_reconciliation(reconciliation=recon, user=zootech, resolution="count_error",
                                        note="двое прошли дважды")
        services.apply_counting_correction(counting_session=recon.session, after_in=5, after_out=0,
                                           reason=CountingCorrection.Reason.DOUBLE_COUNT, user=zootech)
        recon.refresh_from_db()
        assert recon.status == HeadcountReconciliation.Status.MATCHED
        assert recon.resolution == ""
        assert recon.history.count() >= 3


class TestRecordingTime:
    """Поголовье по учёту берётся на время съёмки, а не на время решения проверяющего."""

    def _filmed_now(self, tenant, group, zootech, raw_in):
        from django.utils import timezone

        cs = _session(tenant, group, zootech, raw_in=raw_in)
        cs.recorded_at = timezone.now()
        cs.save(update_fields=["recorded_at"])
        return cs

    def test_transfer_after_recording_is_not_a_discrepancy(self, tenant, group, zootech, herd):
        cs = self._filmed_now(tenant, group, zootech, raw_in=5)
        other = HousingGroupFactory(tenant=tenant, species=group.species)
        moved = herd[0]
        moved.current_group = other
        moved.save()  # перевод внесён после съёмки, до проверки
        services.confirm_counting_session(counting_session=cs, user=zootech)
        recon = cs.reconciliation
        assert (recon.expected_count, recon.discrepancy) == (5, 0)
        assert recon.status == HeadcountReconciliation.Status.MATCHED
        assert recon.changed_since_recording == 1
        assert recon.snapshot_at == cs.recorded_at
        assert moved.inventory_number in {a["inventory_number"] for a in recon.registry_snapshot}

    def test_exit_before_recording_is_counted(self, tenant, group, zootech, herd):
        herd[0].status = Animal.Status.CULLED
        herd[0].save()  # выбыло до съёмки
        cs = self._filmed_now(tenant, group, zootech, raw_in=4)
        services.confirm_counting_session(counting_session=cs, user=zootech)
        assert (cs.reconciliation.expected_count, cs.reconciliation.discrepancy) == (4, 0)
        assert cs.reconciliation.changed_since_recording == 0

    def test_without_recorded_at_uses_session_start(self, tenant, group, zootech, herd):
        from django.utils import timezone

        cs = _session(tenant, group, zootech, raw_in=5)
        cs.started_at = timezone.now()
        cs.save(update_fields=["started_at"])
        assert services.recording_time(cs) == cs.started_at
        cs.started_at = None
        assert services.recording_time(cs) == cs.created_at

    def test_upload_api_rejects_future_recording_time(self, tenant):
        from datetime import timedelta

        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.utils import timezone

        resp = _api(UserFactory(tenant=tenant, role="admin")).post(reverse("uploaded-video-list"), {
            "file": SimpleUploadedFile("a.mp4", b"\x00" * 64, content_type="video/mp4"),
            "recorded_at": (timezone.now() + timedelta(days=1)).isoformat(),
        }, format="multipart")
        assert resp.status_code == 400
        assert "recorded_at" in str(resp.json())


class TestResolve:
    def test_registry_updated_links_events(self, tenant, group, zootech, herd):
        recon = _open_recon(tenant, group, zootech, herd)
        transfer = TransferRecordFactory(animal=herd[0], tenant=tenant, to_group=group)
        culling = CullingDecisionFactory(animal=herd[1], tenant=tenant)
        services.resolve_reconciliation(
            reconciliation=recon, user=zootech, resolution="registry_updated",
            transfer_ids=[transfer.id], culling_ids=[culling.id],
        )
        recon.refresh_from_db()
        assert recon.status == HeadcountReconciliation.Status.RESOLVED
        assert recon.resolved_by == zootech
        assert list(recon.transfer_events.all()) == [transfer]
        assert list(recon.culling_events.all()) == [culling]
        assert UserActionLog.objects.filter(action="headcount_reconciliation_resolve").exists()

    def test_rules(self, tenant, group, zootech, herd):
        recon = _open_recon(tenant, group, zootech, herd)
        with pytest.raises(ValueError):
            services.resolve_reconciliation(reconciliation=recon, user=zootech, resolution="registry_updated")
        with pytest.raises(ValueError):
            services.resolve_reconciliation(reconciliation=recon, user=zootech, resolution="accepted", note=" ")
        with pytest.raises(ValueError):
            services.resolve_reconciliation(reconciliation=recon, user=zootech, resolution="magic", note="x")
        elsewhere = TransferRecordFactory(animal=herd[0], tenant=tenant)
        with pytest.raises(ValueError):
            services.resolve_reconciliation(reconciliation=recon, user=zootech, resolution="registry_updated",
                                            transfer_ids=[elsewhere.id])
        foreign = CullingDecisionFactory()
        with pytest.raises(ValueError):
            services.resolve_reconciliation(reconciliation=recon, user=zootech, resolution="registry_updated",
                                            culling_ids=[foreign.id])
        with pytest.raises(PermissionError):
            services.resolve_reconciliation(reconciliation=recon, user=UserFactory(tenant=TenantFactory()),
                                            resolution="accepted", note="x")
        services.resolve_reconciliation(reconciliation=recon, user=zootech, resolution="accepted", note="ок")
        with pytest.raises(ValueError):
            services.resolve_reconciliation(reconciliation=recon, user=zootech, resolution="accepted", note="ещё")


class TestApi:
    def test_list_filters_and_resolve(self, tenant, group, zootech, herd):
        recon = _open_recon(tenant, group, zootech, herd)
        api = _api(zootech)
        base = "/api/headcount-reconciliations/"
        assert len(api.get(base).json()["results"]) == 1
        assert api.get(base, {"status": "matched"}).json()["results"] == []
        assert len(api.get(base, {"group": str(group.id), "session": str(recon.session_id)}).json()["results"]) == 1
        r = api.post(f"{base}{recon.id}/resolve/", {"resolution": "registry_updated"}, format="json")
        assert r.status_code == 400
        r = api.post(f"{base}{recon.id}/resolve/", {"resolution": "count_error", "note": "двойной счёт"},
                     format="json")
        assert r.status_code == 200, r.content
        assert r.json()["status"] == "resolved"
        assert r.json()["target_group_name"] == group.name

    def test_resolve_needs_registry_right(self, tenant, group, zootech, herd):
        recon = _open_recon(tenant, group, zootech, herd)
        with mock.patch("apps.cv.views.user_has_permission", return_value=False):
            r = _api(zootech).post(f"/api/headcount-reconciliations/{recon.id}/resolve/",
                                   {"resolution": "accepted", "note": "x"}, format="json")
        assert r.status_code == 403

    def test_session_api_rejects_foreign_group(self, tenant, zootech):
        camera = CameraDevice.objects.create(tenant=tenant, name="Gate", kind=CameraDevice.Kind.MOCK)
        foreign = HousingGroupFactory(tenant=TenantFactory())
        r = _api(UserFactory(tenant=tenant, role="admin")).post("/api/counting-sessions/", {
            "camera": str(camera.id), "species": str(SpeciesFactory().id), "target_group": str(foreign.id),
        }, format="json")
        assert r.status_code == 400
        assert "target_group" in r.json()


class TestPages:
    def test_list_detail_and_resolve(self, tenant, group, zootech, herd):
        recon = _open_recon(tenant, group, zootech, herd)
        transfer = TransferRecordFactory(animal=herd[0], tenant=tenant, to_group=group)
        client = Client()
        client.force_login(zootech)
        assert group.name in client.get(reverse("cv:reconciliations")).content.decode()
        assert client.get(reverse("cv:reconciliations"), {"status": "open"}).status_code == 200
        url = reverse("cv:reconciliation_detail", args=[recon.pk])
        page = client.get(url).content.decode()
        assert str(transfer.id) in page
        assert herd[0].inventory_number in page
        bad = client.post(url, {"resolution": "registry_updated"})
        assert "alert-danger" in bad.content.decode()
        bad_id = client.post(url, {"resolution": "registry_updated", "transfer_ids": ["not-a-uuid"]})
        assert "alert-danger" in bad_id.content.decode()
        ok = client.post(url, {"resolution": "registry_updated", "transfer_ids": [str(transfer.id)]})
        assert ok.status_code == 302
        recon.refresh_from_db()
        assert recon.status == HeadcountReconciliation.Status.RESOLVED
        assert herd[0].inventory_number in client.get(url).content.decode()

    def test_access_rules(self, tenant, group, zootech, herd):
        recon = _open_recon(tenant, group, zootech, herd)
        url = reverse("cv:reconciliation_detail", args=[recon.pk])
        stranger = Client()
        stranger.force_login(UserFactory(tenant=TenantFactory(), role="admin"))
        assert stranger.get(url).status_code == 403
        assert stranger.post(url, {"resolution": "accepted", "note": "x"}).status_code == 403
        client = Client()
        client.force_login(zootech)
        with mock.patch("apps.cv.web_views.user_has_permission", return_value=False):
            assert client.post(url, {"resolution": "accepted", "note": "x"}).status_code == 403
        missing = reverse("cv:reconciliation_detail", args=[uuid.uuid4()])
        assert client.get(missing).status_code == 404

    def test_session_page_and_dashboards(self, tenant, group, zootech, herd):
        recon = _open_recon(tenant, group, zootech, herd)
        pending = _session(tenant, group, zootech)
        client = Client()
        client.force_login(zootech)
        detail = client.get(reverse("cv:counting_detail", args=[recon.session_id])).content.decode()
        assert reverse("cv:reconciliation_detail", args=[recon.pk]) in detail
        assert group.name in client.get(reverse("cv:counting_detail", args=[pending.pk])).content.decode()
        admin = UserFactory(tenant=tenant, role="admin")
        client.force_login(admin)
        health = client.get(reverse("farm_health_dashboard")).content.decode()
        assert reverse("cv:reconciliation_detail", args=[recon.pk]) in health
        occupancy = _api(admin).get("/api/analytics/groups/").json()["groups"]
        row = next(g for g in occupancy if g["id"] == str(group.id))
        assert row["animal_count"] == 5
        assert row["camera_check"]["discrepancy"] == 2
        assert client.get(reverse("cv:counting")).status_code == 200
        assert client.get(reverse("cv:video_upload")).status_code == 200


class TestHeadcountRule:
    def test_lists_count_only_present_animals(self, tenant, group, herd):
        admin = UserFactory(tenant=tenant, role="admin")
        client = Client()
        client.force_login(admin)
        page = client.get(reverse("group_list"))
        assert next(g for g in page.context["groups"] if g.pk == group.pk).animal_count == 5
        groups = _api(admin).get("/api/groups/").json()["results"]
        assert next(g for g in groups if g["id"] == str(group.id))["animal_count"] == 5


def test_uploaded_video_session_inherits_target_group(tenant, group, media, clip):  # noqa: F811
    CameraDevice.objects.create(tenant=tenant, name="Cam", kind=CameraDevice.Kind.MOCK)
    uv = _uploaded(tenant, media, clip, frame_skip=2, target_group=group)
    with mock.patch.object(counting, "get_detector", return_value=BrightBlobDetector()):
        uv = services.process_uploaded_video(uploaded_video_id=uv.id)
    assert uv.status == UploadedVideo.Status.COMPLETED, uv.error_message
    session = uv.counting_session
    assert session.target_group == group
    assert session.status == CountingSession.Status.AWAITING_REVIEW
    assert session.pipeline_params["frame_skip"] == 2
    assert session.detector_kind == CountingSession.DetectorKind.MODEL
    assert session.recorded_at == uv.created_at  # время съёмки не указано — берётся время загрузки


def test_reconciliation_str(tenant, group, zootech, herd):
    recon = _open_recon(tenant, group, zootech, herd)
    text = str(recon)
    assert group.name in text and str(recon.observed_count) in text and str(recon.expected_count) in text


def test_upload_api_accepts_target_group_of_own_tenant_only(tenant, group, zootech):
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.cv import video_processing as vp

    api = _api(UserFactory(tenant=tenant, role="admin"))
    foreign = HousingGroupFactory(tenant=TenantFactory())

    def post(group_id):
        return api.post(reverse("uploaded-video-list"), {
            "file": SimpleUploadedFile("clip.mp4", b"\x00" * 64, content_type="video/mp4"),
            "target_group_id": str(group_id)}, format="multipart")

    with mock.patch.object(vp, "validate_video_file", return_value=("video/mp4", "b" * 64)):
        assert post(foreign.id).status_code == 404
        resp = post(group.id)
    assert resp.status_code == 201, resp.content
    assert UploadedVideo.objects.get(tenant=tenant).target_group == group
