"""Ворота проверки подсчёта: результат алгоритма становится учётным только после решения человека."""
from importlib import import_module
from importlib import metadata as importlib_metadata
from unittest import mock

import pytest
from django.apps import apps as django_apps
from django.test import Client
from django.urls import reverse
from rest_framework.test import APIClient

from apps.accounts.models import UserActionLog
from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras.models import CameraDevice
from apps.core.tests.factories import SpeciesFactory
from apps.cv import services
from apps.cv.models import CountingCorrection, CountingEvent, CountingSession
from apps.cv.pipelines.counting import CountingPipeline, Detection, HeuristicDetector

pytestmark = pytest.mark.django_db


@pytest.fixture
def tenant():
    return TenantFactory()


@pytest.fixture
def operator(tenant):
    return UserFactory(tenant=tenant, role="zootech")


@pytest.fixture
def reviewer(tenant):
    return UserFactory(tenant=tenant, role="admin")


@pytest.fixture
def camera(tenant):
    return CameraDevice.objects.create(tenant=tenant, name="Gate", kind=CameraDevice.Kind.MOCK)


def _session(tenant, camera, operator, status=CountingSession.Status.AWAITING_REVIEW, **kw):
    defaults = {"raw_count_in": 10, "raw_count_out": 2, "zone_config": {"line": [[0, 10], [100, 10]]}}
    defaults.update(kw)
    return CountingSession.objects.create(
        tenant=tenant, camera=camera, species=SpeciesFactory(), operator=operator, status=status, **defaults,
    )


def _api(user):
    from apps.accounts.tests.tokens import bearer_token

    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {bearer_token(user)}")
    return c


class TestConfirmedValues:
    def test_unreviewed_result_is_not_an_inventory_value(self, tenant, camera, operator):
        cs = _session(tenant, camera, operator)
        assert cs.is_confirmed is False
        assert cs.confirmed_count_in is None
        assert cs.confirmed_count_out is None
        assert cs.confirmed_net is None
        # Рабочее значение по-прежнему доступно для интерфейса.
        assert cs.net_count == 8

    def test_completed_without_decision_is_not_confirmed(self, tenant, camera, operator):
        cs = _session(tenant, camera, operator, status=CountingSession.Status.COMPLETED)
        assert cs.is_confirmed is False


class TestConfirm:
    def test_confirm_makes_raw_values_official(self, tenant, camera, operator, reviewer):
        cs = _session(tenant, camera, operator)
        correction = services.confirm_counting_session(counting_session=cs, user=reviewer, note="Сверил с журналом")
        cs.refresh_from_db()
        assert correction.reason == CountingCorrection.Reason.CONFIRMED
        assert (correction.before_count_in, correction.after_count_in) == (10, 10)
        assert cs.status == CountingSession.Status.COMPLETED
        assert cs.review_outcome == CountingSession.ReviewOutcome.CONFIRMED_UNCHANGED
        assert cs.reviewer == reviewer
        assert cs.reviewed_at is not None
        assert cs.review_note == "Сверил с журналом"
        assert (cs.confirmed_count_in, cs.confirmed_count_out, cs.confirmed_net) == (10, 2, 8)
        assert UserActionLog.objects.filter(action="counting_confirm", object_id=cs.id).exists()

    @pytest.mark.parametrize("status", [
        CountingSession.Status.DRAFT, CountingSession.Status.RUNNING,
        CountingSession.Status.COMPLETED, CountingSession.Status.CANCELLED,
    ])
    def test_confirm_only_awaiting_review(self, tenant, camera, operator, reviewer, status):
        cs = _session(tenant, camera, operator, status=status)
        with pytest.raises(ValueError):
            services.confirm_counting_session(counting_session=cs, user=reviewer)

    def test_foreign_tenant_cannot_confirm(self, tenant, camera, operator):
        cs = _session(tenant, camera, operator)
        with pytest.raises(PermissionError):
            services.confirm_counting_session(counting_session=cs, user=UserFactory(tenant=TenantFactory()))


class TestCorrect:
    def test_correction_marks_outcome_corrected(self, tenant, camera, operator, reviewer):
        cs = _session(tenant, camera, operator)
        services.apply_counting_correction(
            counting_session=cs, after_in=12, after_out=2,
            reason=CountingCorrection.Reason.MISSED, user=reviewer,
        )
        cs.refresh_from_db()
        assert cs.review_outcome == CountingSession.ReviewOutcome.CORRECTED
        assert (cs.raw_count_in, cs.confirmed_count_in) == (10, 12)
        assert UserActionLog.objects.filter(action="counting_correct", object_id=cs.id).exists()

    def test_correction_back_to_raw_is_confirmation(self, tenant, camera, operator, reviewer):
        cs = _session(tenant, camera, operator)
        services.apply_counting_correction(
            counting_session=cs, after_in=10, after_out=2,
            reason=CountingCorrection.Reason.CONFIRMED, user=reviewer,
        )
        cs.refresh_from_db()
        assert cs.review_outcome == CountingSession.ReviewOutcome.CONFIRMED_UNCHANGED

    def test_recorrection_keeps_full_chain(self, tenant, camera, operator, reviewer):
        cs = _session(tenant, camera, operator)
        services.confirm_counting_session(counting_session=cs, user=reviewer)
        services.apply_counting_correction(
            counting_session=cs, after_in=11, after_out=2,
            reason=CountingCorrection.Reason.MISSED, user=reviewer,
        )
        chain = list(cs.corrections.order_by("created_at").values_list("before_count_in", "after_count_in"))
        assert chain == [(10, 10), (10, 11)]

    def test_confirmed_reason_with_changed_values_rejected(self, tenant, camera, operator, reviewer):
        cs = _session(tenant, camera, operator)
        with pytest.raises(ValueError):
            services.apply_counting_correction(
                counting_session=cs, after_in=9, after_out=2,
                reason=CountingCorrection.Reason.CONFIRMED, user=reviewer,
            )

    @pytest.mark.parametrize("status", [CountingSession.Status.DRAFT, CountingSession.Status.CANCELLED])
    def test_cannot_correct_unprocessed_or_rejected(self, tenant, camera, operator, reviewer, status):
        cs = _session(tenant, camera, operator, status=status)
        with pytest.raises(ValueError):
            services.apply_counting_correction(
                counting_session=cs, after_in=1, after_out=0,
                reason=CountingCorrection.Reason.OTHER, user=reviewer,
            )

    def test_negative_and_foreign_event_rejected(self, tenant, camera, operator, reviewer):
        cs = _session(tenant, camera, operator)
        with pytest.raises(ValueError):
            services.apply_counting_correction(
                counting_session=cs, after_in=-1, after_out=0,
                reason=CountingCorrection.Reason.OTHER, user=reviewer,
            )
        other = _session(tenant, camera, operator)
        event = CountingEvent.objects.create(
            tenant=tenant, session=other, direction=CountingEvent.Direction.IN, occurred_at="2026-11-19T10:00Z",
        )
        with pytest.raises(ValueError):
            services.apply_counting_correction(
                counting_session=cs, after_in=1, after_out=0,
                reason=CountingCorrection.Reason.OTHER, user=reviewer, target_event=event,
            )


class TestReject:
    def test_reject_keeps_result_out_of_inventory(self, tenant, camera, operator, reviewer):
        cs = _session(tenant, camera, operator)
        services.reject_counting_session(counting_session=cs, user=reviewer, note="  Камера сдвинута  ")
        cs.refresh_from_db()
        assert cs.status == CountingSession.Status.CANCELLED
        assert cs.review_outcome == CountingSession.ReviewOutcome.REJECTED
        assert cs.review_note == "Камера сдвинута"
        assert cs.is_confirmed is False
        assert UserActionLog.objects.filter(action="counting_reject", object_id=cs.id).exists()
        with pytest.raises(ValueError):
            services.apply_counting_correction(
                counting_session=cs, after_in=1, after_out=0,
                reason=CountingCorrection.Reason.OTHER, user=reviewer,
            )

    def test_reject_needs_reason_and_awaiting_status(self, tenant, camera, operator, reviewer):
        cs = _session(tenant, camera, operator)
        with pytest.raises(ValueError):
            services.reject_counting_session(counting_session=cs, user=reviewer, note="   ")
        draft = _session(tenant, camera, operator, status=CountingSession.Status.DRAFT)
        with pytest.raises(ValueError):
            services.reject_counting_session(counting_session=draft, user=reviewer, note="нет")


class TestIndependentReview:
    def test_operator_cannot_review_own_session_when_enabled(self, tenant, camera, operator, reviewer):
        tenant.require_independent_count_review = True
        tenant.save()
        cs = _session(tenant, camera, operator)
        operator.role = "admin"
        operator.save()
        with pytest.raises(PermissionError):
            services.confirm_counting_session(counting_session=cs, user=operator)
        services.confirm_counting_session(counting_session=cs, user=reviewer)

    def test_operator_may_review_own_session_by_default(self, tenant, camera, operator):
        cs = _session(tenant, camera, operator)
        services.confirm_counting_session(counting_session=cs, user=operator)
        cs.refresh_from_db()
        assert cs.reviewer == operator


class TestApi:
    def test_patch_cannot_bypass_review(self, tenant, camera, operator, reviewer):
        cs = _session(tenant, camera, operator)
        api = _api(reviewer)
        url = f"/api/counting-sessions/{cs.id}/"
        r = api.patch(url, {"status": "completed", "corrected_count_in": 99}, format="json")
        assert r.status_code == 200
        cs.refresh_from_db()
        assert cs.status == CountingSession.Status.AWAITING_REVIEW
        assert cs.corrected_count_in is None
        r = api.patch(url, {"zone_config": {"line": [[1, 1], [2, 2]]}}, format="json")
        assert r.status_code == 400
        assert "zone_config" in r.json()
        r = api.patch(url, {"notes": "Пояснение"}, format="json")
        assert r.status_code == 200

    def test_draft_settings_editable(self, tenant, camera, operator, reviewer):
        cs = _session(tenant, camera, operator, status=CountingSession.Status.DRAFT)
        r = _api(reviewer).patch(f"/api/counting-sessions/{cs.id}/", {"direction": "out_of_pen"}, format="json")
        assert r.status_code == 200
        cs.refresh_from_db()
        assert cs.direction == "out_of_pen"

    def test_confirm_reject_and_journal(self, tenant, camera, operator, reviewer):
        api = _api(reviewer)
        cs = _session(tenant, camera, operator)
        r = api.post(f"/api/counting-sessions/{cs.id}/confirm/", {"note": "ок"}, format="json")
        assert r.status_code == 201, r.content
        assert r.json()["reason"] == "confirmed"
        r = api.post(f"/api/counting-sessions/{cs.id}/confirm/", {}, format="json")
        assert r.status_code == 400
        body = api.get(f"/api/counting-sessions/{cs.id}/").json()
        assert body["is_confirmed"] is True
        assert body["confirmed_net"] == 8
        assert body["review_outcome"] == "confirmed_unchanged"
        assert len(api.get(f"/api/counting-sessions/{cs.id}/corrections/").json()) == 1

        other = _session(tenant, camera, operator)
        assert api.post(f"/api/counting-sessions/{other.id}/reject/", {}, format="json").status_code == 400
        r = api.post(f"/api/counting-sessions/{other.id}/reject/", {"note": "не та группа"}, format="json")
        assert r.status_code == 200, r.content
        assert r.json()["status"] == "cancelled"
        r = api.post(f"/api/counting-sessions/{other.id}/reject/", {"note": "ещё раз"}, format="json")
        assert r.status_code == 400

    def test_independent_review_returns_403(self, tenant, camera, operator):
        tenant.require_independent_count_review = True
        tenant.save()
        operator.role = "admin"
        operator.save()
        cs = _session(tenant, camera, operator)
        r = _api(operator).post(f"/api/counting-sessions/{cs.id}/confirm/", {}, format="json")
        assert r.status_code == 403
        r = _api(operator).post(f"/api/counting-sessions/{cs.id}/correct/", {
            "after_count_in": 1, "after_count_out": 0, "reason": "missed",
        }, format="json")
        assert r.status_code == 403


class TestDetailPage:
    def test_awaiting_review_shows_decisions(self, tenant, camera, operator, reviewer):
        cs = _session(tenant, camera, operator, detector_kind=CountingSession.DetectorKind.MODEL,
                      pipeline_params={"min_score": 0.25})
        client = Client()
        client.force_login(reviewer)
        html = client.get(reverse("cv:counting_detail", args=[cs.pk])).content.decode()
        assert "#confirmModal" in html
        assert "#rejectModal" in html
        assert "min_score" in html
        assert 'data-action="submitReviewDecision"' in html

    def test_heuristic_session_offers_no_plain_confirmation(self, tenant, camera, operator, reviewer):
        cs = _session(tenant, camera, operator, detector_kind=CountingSession.DetectorKind.HEURISTIC)
        client = Client()
        client.force_login(reviewer)
        html = client.get(reverse("cv:counting_detail", args=[cs.pk])).content.decode()
        assert 'data-bs-target="#confirmModal"' not in html
        assert 'data-bs-target="#correctionModal"' in html and 'data-bs-target="#rejectModal"' in html


class TestHeuristicResult:
    """Число демонстрационного детектора не становится учётным без ввода человеком."""

    def test_confirm_unchanged_refused(self, tenant, camera, operator, reviewer):
        cs = _session(tenant, camera, operator, detector_kind=CountingSession.DetectorKind.HEURISTIC)
        with pytest.raises(ValueError, match="эвристического"):
            services.confirm_counting_session(counting_session=cs, user=reviewer)
        with pytest.raises(ValueError, match="эвристического"):
            services.apply_counting_correction(counting_session=cs, after_in=cs.raw_count_in,
                                               after_out=cs.raw_count_out,
                                               reason=CountingCorrection.Reason.CONFIRMED, user=reviewer)
        cs.refresh_from_db()
        assert cs.status == CountingSession.Status.AWAITING_REVIEW and cs.is_confirmed is False

    def test_reviewer_entered_count_accepted(self, tenant, camera, operator, reviewer):
        cs = _session(tenant, camera, operator, detector_kind=CountingSession.DetectorKind.HEURISTIC)
        services.apply_counting_correction(counting_session=cs, after_in=7, after_out=0,
                                           reason=CountingCorrection.Reason.MISSED, user=reviewer)
        cs.refresh_from_db()
        assert cs.is_confirmed and cs.confirmed_count_in == 7

    def test_api_confirm_refused(self, tenant, camera, operator, reviewer):
        cs = _session(tenant, camera, operator, detector_kind=CountingSession.DetectorKind.HEURISTIC)
        r = _api(reviewer).post(f"/api/counting-sessions/{cs.id}/confirm/", {}, format="json")
        assert r.status_code == 400
        cs.refresh_from_db()
        assert cs.status == CountingSession.Status.AWAITING_REVIEW

    def test_operator_blocked_by_independent_review(self, tenant, camera, operator):
        tenant.require_independent_count_review = True
        tenant.save()
        cs = _session(tenant, camera, operator)
        client = Client()
        client.force_login(operator)
        response = client.get(reverse("cv:counting_detail", args=[cs.pk]))
        assert response.context["blocked_by_independent_review"] is True
        assert response.context["can_review"] is False
        assert "#confirmModal" not in response.content.decode()

    def test_confirmed_and_rejected_banners(self, tenant, camera, operator, reviewer):
        confirmed = _session(tenant, camera, operator)
        services.confirm_counting_session(counting_session=confirmed, user=reviewer)
        rejected = _session(tenant, camera, operator)
        services.reject_counting_session(counting_session=rejected, user=reviewer, note="Сдвинута камера")
        client = Client()
        client.force_login(reviewer)
        assert reviewer.email in client.get(reverse("cv:counting_detail", args=[confirmed.pk])).content.decode()
        assert "Сдвинута камера" in client.get(reverse("cv:counting_detail", args=[rejected.pk])).content.decode()
        listing = client.get(reverse("cv:counting")).content.decode()
        assert "badge bg-success" in listing


class TestPipelineProvenance:
    def test_keep_classes_by_id_and_name(self):
        dets = [
            Detection(bbox=(0, 0, 10, 10), score=0.9, class_id=18, class_name="sheep"),
            Detection(bbox=(20, 0, 30, 10), score=0.9, class_id=0, class_name="person"),
            Detection(bbox=(40, 0, 50, 10), score=0.9, class_id=19, class_name="cow"),
        ]
        by_id = CountingPipeline(detector=None, zone_config={}, keep_classes=[18])
        by_name = CountingPipeline(detector=None, zone_config={}, keep_classes=["Cow", "18"])
        everything = CountingPipeline(detector=None, zone_config={})
        assert [d.class_id for d in dets if by_id._class_allowed(d)] == [18]
        assert [d.class_id for d in dets if by_name._class_allowed(d)] == [18, 19]
        assert all(everything._class_allowed(d) for d in dets)

    def test_step_uses_given_detections(self):
        detector = mock.Mock()
        pipeline = CountingPipeline(detector=detector, zone_config={"line": [[0, 5], [100, 5]]})
        pipeline.step(None, 0, detections=[Detection(bbox=(0, 0, 10, 10), score=0.9)])
        detector.detect.assert_not_called()

    def test_snapshot_describes_zone_and_tracker(self):
        line = CountingPipeline(detector=HeuristicDetector(), zone_config={"line": [[0, 5], [100, 5]]})
        snap = line.params_snapshot()
        assert snap["detector"] == "heuristic"
        assert snap["tracker"]["kind"] == "iou_greedy"
        assert snap["zone"] == {"kind": "line", "line": [[0.0, 5.0], [100.0, 5.0]]}
        gate = CountingPipeline(detector=mock.Mock(), zone_config={
            "gate": {"line_a": [[0, 5], [100, 5]], "line_b": [[0, 9], [100, 9]]},
        }).params_snapshot()
        assert gate["detector"] == "model"
        assert gate["zone"]["line_b"] == [[0.0, 9.0], [100.0, 9.0]]
        polygon = CountingPipeline(detector=mock.Mock(), zone_config={
            "polygon": [[0, 0], [10, 0], [10, 10]],
        }).params_snapshot()
        assert polygon["zone"]["polygon"][2] == [10.0, 10.0]

    def test_helpers(self):
        assert services.direction_mode_for(CountingSession.Direction.BOTH) == "into_pen"
        assert services.direction_mode_for(CountingSession.Direction.OUT_OF_PEN) == "out_of_pen"
        assert services.keep_classes_for(None) == []
        model = mock.Mock(config_json={"keep_classes": [18]})
        assert services.keep_classes_for(model) == [18]
        with mock.patch.object(importlib_metadata, "version", side_effect=importlib_metadata.PackageNotFoundError):
            versions = services.software_versions()
        assert versions["numpy"] is None
        assert versions["astra"]

    def test_run_records_provenance(self, tenant, camera, operator):
        from apps.cameras import services as cam_services

        cam_session = cam_services.start_session(tenant=tenant, camera=camera, operator=operator)
        cam_services.capture_rgb_for_session(session=cam_session)
        cs = _session(tenant, camera, operator, status=CountingSession.Status.DRAFT, camera_session=cam_session,
                      direction=CountingSession.Direction.BOTH,
                      zone_config={"polygon": [[0, 0], [50, 0], [50, 50]]})
        services.run_counting_on_session(counting_session=cs)
        cs.refresh_from_db()
        assert cs.status == CountingSession.Status.AWAITING_REVIEW
        assert cs.review_requested_at == cs.finished_at
        assert cs.detector_kind == CountingSession.DetectorKind.HEURISTIC
        assert cs.pipeline_params["zone"]["kind"] == "polygon"
        assert cs.pipeline_params["frames"] == 1
        assert cs.pipeline_params["software"]["astra"]


class TestMigrationBackfill:
    def test_backfill_restores_decisions_from_journal(self, tenant, camera, operator, reviewer):
        migration = import_module("apps.cv.migrations.0005_counting_review_gate")
        waiting = _session(tenant, camera, operator)
        corrected = _session(tenant, camera, operator, status=CountingSession.Status.COMPLETED)
        confirmed = _session(tenant, camera, operator, status=CountingSession.Status.COMPLETED)
        orphan = _session(tenant, camera, operator, status=CountingSession.Status.COMPLETED)
        for session, after_in in ((corrected, 12), (confirmed, 10)):
            CountingCorrection.objects.create(
                tenant=tenant, session=session, before_count_in=10, before_count_out=2,
                after_count_in=after_in, after_count_out=2, reason="other", corrected_by=reviewer,
            )
        migration.backfill_review(django_apps, None)
        for s in (waiting, corrected, confirmed, orphan):
            s.refresh_from_db()
        assert waiting.review_requested_at is not None
        assert corrected.review_outcome == "corrected"
        assert corrected.reviewer == reviewer
        assert confirmed.review_outcome == "confirmed_unchanged"
        assert orphan.review_outcome == ""
        assert orphan.is_confirmed is False


def test_settings_page_saves_independent_review(tenant):
    admin = UserFactory(tenant=tenant, role="admin")
    client = Client()
    client.force_login(admin)
    client.post(reverse("admin_settings"), {"name": tenant.name, "require_independent_count_review": "on"})
    tenant.refresh_from_db()
    assert tenant.require_independent_count_review is True
    assert "require_independent_count_review" in client.get(reverse("admin_settings")).content.decode()
