"""API-тесты apps.cameras (DRF). Используют JWT/session auth."""

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras.adapters import CameraManager
from apps.cameras.tests.factories import CameraDeviceFactory
from apps.core.tests.factories import SpeciesFactory

pytestmark = pytest.mark.django_db


def _authed_client(user):
    """DRF APIClient с JWT-токеном для user."""
    from apps.accounts.tests.tokens import bearer_token

    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {bearer_token(user)}")
    return client


class TestCameraDeviceAPI:
    def test_list_returns_only_own_tenant(self):
        t1 = TenantFactory()
        t2 = TenantFactory()
        CameraDeviceFactory(tenant=t1, name="own-cam")
        CameraDeviceFactory(tenant=t2, name="alien-cam")
        u = UserFactory(tenant=t1, role="admin")
        c = _authed_client(u)
        r = c.get("/api/cameras/")
        assert r.status_code == 200
        names = [x["name"] for x in r.json()["results"]]
        assert "own-cam" in names
        assert "alien-cam" not in names

    def test_create_camera_admin(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        c = _authed_client(u)
        r = c.post("/api/cameras/", {
            "name": "new-cam",
            "kind": "mock",
            "serial_number": "S1",
            "supports_rgb": True,
            "supports_depth": True,
            "supports_point_cloud": True,
            "supports_imu": False,
        }, format="json")
        assert r.status_code == 201, r.content
        assert r.json()["name"] == "new-cam"

    def test_create_camera_viewer_forbidden(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="viewer")
        c = _authed_client(u)
        r = c.post("/api/cameras/", {"name": "x", "kind": "mock"}, format="json")
        assert r.status_code == 403

    def test_discovery(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        c = _authed_client(u)
        r = c.get("/api/cameras/discovery/")
        assert r.status_code == 200
        data = r.json()
        assert "devices" in data


class TestSessionFlowAPI:
    def teardown_method(self):
        for slot in list(CameraManager.instance().list_open()):
            CameraManager.instance().close(slot["kind"], slot["serial"])

    def test_start_session_and_capture(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="zootech")
        cam = CameraDeviceFactory(
            tenant=t, kind="mock", serial_number="api-test-cam",
            config_json={"resolution": (96, 72)},
        )
        sp = SpeciesFactory()
        c = _authed_client(u)
        r = c.post("/api/camera-sessions/start/", {
            "camera_id": str(cam.id),
            "species_id": str(sp.id),
            "name": "API test",
        }, format="json")
        assert r.status_code == 201, r.content
        session_id = r.json()["id"]

        # RGB capture
        r = c.post(f"/api/camera-sessions/{session_id}/capture-rgb/", {}, format="json")
        assert r.status_code == 201, r.content
        assert r.json()["kind"] == "rgb"
        assert r.json()["is_mock"] is True

        # Depth capture
        r = c.post(f"/api/camera-sessions/{session_id}/capture-depth/", {}, format="json")
        assert r.status_code == 201

        # Point cloud raw
        r = c.post(f"/api/camera-sessions/{session_id}/capture-point-cloud-raw/", {}, format="json")
        assert r.status_code == 201
        pc_id = r.json()["id"]

        # Reconstruction
        r = c.post(f"/api/point-clouds/{pc_id}/reconstruct/", {}, format="json")
        assert r.status_code == 201, r.content
        assert r.json()["kind"] == "reconstructed"

        # Finish session
        r = c.post(f"/api/camera-sessions/{session_id}/finish/", {"status": "completed"}, format="json")
        assert r.status_code == 200
        assert r.json()["status"] == "completed"


class TestTenantIsolationAPI:
    def test_alien_session_404(self):
        t1 = TenantFactory()
        t2 = TenantFactory()
        u1 = UserFactory(tenant=t1, role="admin")
        cam_t2 = CameraDeviceFactory(tenant=t2)
        sp = SpeciesFactory()
        # Создадим сессию у t2 напрямую и попытаемся прочитать с user t1.
        from django.utils import timezone

        from apps.cameras.models import CameraSession

        s = CameraSession.objects.create(
            tenant=t2, camera=cam_t2, species=sp, mode="manual",
            status="completed", started_at=timezone.now(),
        )
        c = _authed_client(u1)
        r = c.get(f"/api/camera-sessions/{s.id}/")
        assert r.status_code in (404, 403)


class TestAgentHeartbeat:
    def test_heartbeat_without_token_403(self, settings):
        settings.CAMERA_AGENT_TOKEN = "secret-agent-token-32-chars-xxxxx"
        cam = CameraDeviceFactory()
        client = APIClient()
        r = client.post(
            f"/api/agent/cameras/{cam.id}/heartbeat/",
            {"status": "online"},
            format="json",
        )
        assert r.status_code == 403

    def test_heartbeat_with_token_ok(self, settings):
        settings.CAMERA_AGENT_TOKEN = "secret-agent-token-32-chars-xxxxx"
        cam = CameraDeviceFactory()
        client = APIClient()
        r = client.post(
            f"/api/agent/cameras/{cam.id}/heartbeat/",
            {"status": "online", "last_error": "", "sdk_version": "test-1.0"},
            format="json",
            HTTP_X_AGENT_TOKEN="secret-agent-token-32-chars-xxxxx",
        )
        assert r.status_code == 200, r.content
        cam.refresh_from_db()
        assert cam.status == "online"
        assert cam.sdk_version == "test-1.0"

    def test_heartbeat_without_configured_token_blocked(self, settings):
        # Production guard: если в settings нет токена — agent endpoint всегда 403.
        settings.CAMERA_AGENT_TOKEN = ""
        cam = CameraDeviceFactory()
        client = APIClient()
        r = client.post(
            f"/api/agent/cameras/{cam.id}/heartbeat/",
            {"status": "online"},
            format="json",
            HTTP_X_AGENT_TOKEN="anything",
        )
        assert r.status_code == 403
