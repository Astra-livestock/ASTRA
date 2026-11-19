"""API-тесты apps.cv."""
import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras import services as cam_services
from apps.cameras.adapters import CameraManager
from apps.cameras.tests.factories import CameraDeviceFactory
from apps.core.tests.factories import AnimalFactory, SpeciesFactory
from apps.cv.models import CountingSession
from apps.cv.tests.factories import (
    HealthAssessmentFactory,
    ModelVersionFactory,
)

pytestmark = pytest.mark.django_db


def _client(user):
    from apps.accounts.tests.tokens import bearer_token

    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {bearer_token(user)}")
    return c


class TestModelVersionAPI:
    def test_admin_can_create(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        c = _client(u)
        r = c.post("/api/models/", {
            "name": "yolo-cattle",
            "task": "detection",
            "version": "1.0.0",
            "framework": "onnx",
            "device": "cpu",
            "is_baseline": False,
            "status": "draft",
        }, format="json")
        assert r.status_code == 201, r.content

    def test_zootech_cannot_create(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="zootech")
        c = _client(u)
        r = c.post("/api/models/", {
            "name": "x", "task": "detection", "version": "1.0", "device": "cpu",
        }, format="json")
        assert r.status_code == 403

    def test_anyone_can_list(self):
        ModelVersionFactory()
        t = TenantFactory()
        u = UserFactory(tenant=t, role="viewer")
        c = _client(u)
        r = c.get("/api/models/")
        assert r.status_code == 200


class TestCountingSessionAPI:
    def teardown_method(self):
        CameraManager.instance().close_all()

    def test_create_and_correct(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        sp = SpeciesFactory()
        cam = CameraDeviceFactory(tenant=t)
        c = _client(u)
        # Create.
        r = c.post("/api/counting-sessions/", {
            "camera": str(cam.id),
            "species": str(sp.id),
            "direction": "into_pen",
            "zone_config": {"line": [[100, 0], [100, 480]]},
        }, format="json")
        assert r.status_code == 201, r.content
        sid = r.json()["id"]

        # Черновик, по которому подсчёт не запускали, исправить нельзя.
        r = c.post(f"/api/counting-sessions/{sid}/correct/", {
            "after_count_in": 12, "after_count_out": 0, "reason": "missed",
        }, format="json")
        assert r.status_code == 400, r.content
        CountingSession.objects.filter(pk=sid).update(status=CountingSession.Status.AWAITING_REVIEW)

        # Correct.
        r = c.post(f"/api/counting-sessions/{sid}/correct/", {
            "after_count_in": 12, "after_count_out": 0,
            "reason": "missed", "note": "Пропустили двух",
        }, format="json")
        assert r.status_code == 201, r.content
        # Сессия теперь corrected_count == 12.
        r2 = c.get(f"/api/counting-sessions/{sid}/")
        assert r2.json()["corrected_count_in"] == 12

    def test_viewer_cannot_create(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="viewer")
        sp = SpeciesFactory()
        cam = CameraDeviceFactory(tenant=t)
        c = _client(u)
        r = c.post("/api/counting-sessions/", {
            "camera": str(cam.id), "species": str(sp.id), "direction": "into_pen",
        }, format="json")
        assert r.status_code == 403


class TestHealthAssessmentAPI:
    def teardown_method(self):
        CameraManager.instance().close_all()

    def test_score_and_override(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        sp = SpeciesFactory()
        cam = CameraDeviceFactory(
            tenant=t, kind="mock", serial_number="api-hlt",
            config_json={"resolution": (96, 72)},
        )
        animal = AnimalFactory(tenant=t, species=sp)
        # Подготовим сессию + RGB-снимок (через сервис, без HTTP).
        s = cam_services.start_session(tenant=t, camera=cam, operator=u, species=sp, animal=animal)
        cap = cam_services.capture_rgb_for_session(session=s)

        c = _client(u)
        r = c.post("/api/health-assessments/score/", {
            "capture_id": str(cap.id),
            "species_id": str(sp.id),
            "animal_id": str(animal.id),
        }, format="json")
        assert r.status_code == 201, r.content
        aid = r.json()["id"]
        assert 1 <= r.json()["score"] <= 5
        assert r.json()["source"] in ("baseline_heuristic", "model")

        # Override.
        r2 = c.post(f"/api/health-assessments/{aid}/override/", {
            "score": 4, "explanation": "Скорректировано экспертом", "reviewer_comment": "ок",
        }, format="json")
        assert r2.status_code == 201, r2.content
        assert r2.json()["score"] == 4
        assert r2.json()["manual_override"] is True

    def test_score_validation(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        sp = SpeciesFactory()
        animal = AnimalFactory(tenant=t, species=sp)
        a = HealthAssessmentFactory(tenant=t, species=sp, animal=animal, score=3)
        c = _client(u)
        r = c.post(f"/api/health-assessments/{a.id}/override/", {
            "score": 10, "explanation": "плохо",
        }, format="json")
        assert r.status_code == 400
