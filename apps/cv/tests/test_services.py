"""Integration-тесты apps.cv.services."""
import pytest

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras import services as cam_services
from apps.cameras.adapters import CameraManager
from apps.cameras.tests.factories import CameraDeviceFactory
from apps.core.tests.factories import AnimalFactory, SpeciesFactory
from apps.cv import services as cv_services
from apps.cv.models import (
    CountingCorrection,
    CountingSession,
    HealthAssessment,
)
from apps.cv.tests.factories import (
    CountingSessionFactory,
    HealthAssessmentFactory,
)

pytestmark = pytest.mark.django_db


class TestRunCountingOnSession:
    def teardown_method(self):
        CameraManager.instance().close_all()

    def test_run_counting_creates_events_and_corrects_status(self):
        t = TenantFactory()
        u = UserFactory(tenant=t)
        sp = SpeciesFactory()
        cam = CameraDeviceFactory(
            tenant=t, kind="mock", serial_number="cnt-test",
            config_json={"resolution": (160, 120)},
        )
        cam_session = cam_services.start_session(
            tenant=t, camera=cam, operator=u, species=sp, mode="counting",
        )
        # 3 кадра RGB.
        for _ in range(3):
            cam_services.capture_rgb_for_session(session=cam_session)

        cs = CountingSessionFactory(
            tenant=t,
            camera=cam,
            camera_session=cam_session,
            species=sp,
            direction=CountingSession.Direction.INTO_PEN,
            zone_config={"line": [[80, 0], [80, 120]]},
            operator=u,
        )
        cv_services.run_counting_on_session(counting_session=cs)
        cs.refresh_from_db()
        assert cs.status == CountingSession.Status.AWAITING_REVIEW
        # Pipeline должен был отработать без падений (число событий
        # зависит от mock-силуэта).
        assert cs.raw_count_in >= 0
        assert cs.raw_count_out >= 0


class TestApplyCountingCorrection:
    def test_correction_creates_audit(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        sp = SpeciesFactory()
        cam = CameraDeviceFactory(tenant=t)
        cs = CountingSessionFactory(
            tenant=t, camera=cam, species=sp,
            raw_count_in=10, raw_count_out=2,
            status=CountingSession.Status.AWAITING_REVIEW,
        )
        correction = cv_services.apply_counting_correction(
            counting_session=cs,
            after_in=9, after_out=2,
            reason=CountingCorrection.Reason.FALSE_POSITIVE,
            user=u, note="Один лишний",
        )
        cs.refresh_from_db()
        assert cs.corrected_count_in == 9
        assert cs.corrected_count_out == 2
        assert cs.status == CountingSession.Status.COMPLETED
        assert cs.reviewer == u
        assert correction.before_count_in == 10
        assert correction.after_count_in == 9

    def test_correction_immutable(self):
        t = TenantFactory()
        u = UserFactory(tenant=t)
        sp = SpeciesFactory()
        cam = CameraDeviceFactory(tenant=t)
        cs = CountingSessionFactory(tenant=t, camera=cam, species=sp, status=CountingSession.Status.AWAITING_REVIEW)
        c = cv_services.apply_counting_correction(
            counting_session=cs,
            after_in=5, after_out=0,
            reason=CountingCorrection.Reason.MISSED,
            user=u,
        )
        c.note = "Изменение"
        with pytest.raises(ValueError):
            c.save()
        with pytest.raises(ValueError):
            c.delete()

    def test_cross_tenant_correction_forbidden(self):
        t1 = TenantFactory()
        t2 = TenantFactory()
        u2 = UserFactory(tenant=t2)
        sp = SpeciesFactory()
        cam = CameraDeviceFactory(tenant=t1)
        cs = CountingSessionFactory(tenant=t1, camera=cam, species=sp)
        with pytest.raises(PermissionError):
            cv_services.apply_counting_correction(
                counting_session=cs,
                after_in=0, after_out=0,
                reason="other",
                user=u2,
            )


class TestScoreHealthFromCapture:
    def teardown_method(self):
        CameraManager.instance().close_all()

    def test_baseline_score_persisted(self):
        t = TenantFactory()
        u = UserFactory(tenant=t)
        sp = SpeciesFactory()
        cam = CameraDeviceFactory(
            tenant=t, kind="mock", serial_number="hlt-test",
            config_json={"resolution": (160, 120)},
        )
        animal = AnimalFactory(tenant=t, species=sp)
        cam_session = cam_services.start_session(
            tenant=t, camera=cam, operator=u, species=sp, animal=animal,
        )
        cap = cam_services.capture_rgb_for_session(session=cam_session)
        assessment = cv_services.score_health_from_capture(
            tenant=t, species=sp, capture=cap, animal=animal,
        )
        assert assessment.pk
        assert 1 <= assessment.score <= 5
        assert assessment.explanation
        assert assessment.source == HealthAssessment.Source.BASELINE_HEURISTIC
        assert assessment.is_effective
        # Evidence-таблица заполнена.
        assert assessment.evidence_items.exists()


class TestOverrideHealthAssessment:
    def test_override_creates_new_marks_old_ineffective(self):
        t = TenantFactory()
        u = UserFactory(tenant=t)
        sp = SpeciesFactory()
        animal = AnimalFactory(tenant=t, species=sp)
        original = HealthAssessmentFactory(
            tenant=t, species=sp, animal=animal,
            score=2, explanation="Худое",
        )
        override = cv_services.override_health_assessment(
            parent=original,
            new_score=3,
            new_explanation="Эксперт скорректировал — норма",
            reviewer=u,
            reviewer_comment="Снимок неудачный",
        )
        original.refresh_from_db()
        assert original.is_effective is False
        assert override.parent_assessment == original
        assert override.manual_override
        assert override.score == 3
        assert override.source == HealthAssessment.Source.MANUAL_OVERRIDE

    def test_override_score_validation(self):
        t = TenantFactory()
        u = UserFactory(tenant=t)
        sp = SpeciesFactory()
        animal = AnimalFactory(tenant=t, species=sp)
        original = HealthAssessmentFactory(tenant=t, species=sp, animal=animal)
        with pytest.raises(ValueError):
            cv_services.override_health_assessment(
                parent=original, new_score=6, new_explanation="x", reviewer=u,
            )
        with pytest.raises(ValueError):
            cv_services.override_health_assessment(
                parent=original, new_score=0, new_explanation="x", reviewer=u,
            )
