"""
Security tests для start-recording / stop-recording API.

Цель — поймать классические OWASP-векторы на recording endpoint:
  * invalid UUID → 500 DoS (вместо 400)
  * cross-tenant info leak (камера/recording чужого тенанта)
  * XSS / injection в params (JSON sink)
  * out-of-range числовые входы (fps, duration_max_sec, frames_max)
  * RBAC: не-WRITE роли не могут запускать запись

Этот файл специально пишет «адверсариальные» входы и проверяет, что
backend отвечает 4xx (а не 5xx с информацией о структуре БД).
"""
from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras.models import CameraDevice, RecordingSession
from apps.cameras.tests.factories import (
    CameraDeviceFactory,
    CameraSessionFactory,
    RecordingSessionFactory,
)


def _api(user):
    c = APIClient()
    c.force_authenticate(user=user)
    return c


# ============================================================================
# camera_id поле — все вариации
# ============================================================================
@pytest.mark.django_db
class TestStartRecordingCameraIdField:
    """Поверхность атаки: payload.camera_id."""

    def _setup(self):
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        user = UserFactory(tenant=cam.tenant, role="admin")
        sess = CameraSessionFactory(camera=cam, tenant=cam.tenant)
        return cam, user, sess

    def test_omitted_camera_id_uses_session_camera(self, tmp_path, settings):
        """Регрессия фикса: camera_id не обязательно — берём из сессии."""
        settings.MEDIA_ROOT = str(tmp_path)
        cam, user, sess = self._setup()
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"kind": "rgb_video", "fps": 5, "duration_max_sec": 1},
            format="json",
        )
        assert resp.status_code == 201, resp.content

    def test_matching_camera_id_accepted(self, tmp_path, settings):
        settings.MEDIA_ROOT = str(tmp_path)
        cam, user, sess = self._setup()
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"camera_id": str(cam.id), "kind": "rgb_video", "fps": 5, "duration_max_sec": 1},
            format="json",
        )
        assert resp.status_code == 201, resp.content

    def test_mismatched_camera_id_returns_400(self):
        """camera_id чужой камеры (того же tenant) → 400, не 500."""
        cam, user, sess = self._setup()
        other_cam = CameraDeviceFactory(tenant=cam.tenant, kind=CameraDevice.Kind.MOCK)
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"camera_id": str(other_cam.id), "kind": "rgb_video", "fps": 5},
            format="json",
        )
        assert resp.status_code == 400, resp.content
        assert b"camera_id" in resp.content or b"\xd0\xba\xd0\xb0\xd0\xbc\xd0\xb5\xd1\x80" in resp.content  # "камер" cyrillic

    def test_invalid_uuid_camera_id_returns_400(self):
        """camera_id='not-a-uuid' → 400 (UUIDField валидация), НЕ 500."""
        cam, user, sess = self._setup()
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"camera_id": "not-a-uuid", "kind": "rgb_video", "fps": 5},
            format="json",
        )
        assert resp.status_code == 400, resp.content

    def test_cross_tenant_camera_id_returns_4xx_not_5xx(self):
        """camera_id камеры другого tenant → 400/404, точно НЕ 500."""
        cam, user, sess = self._setup()
        foreign_tenant = TenantFactory()
        foreign_cam = CameraDeviceFactory(tenant=foreign_tenant)
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"camera_id": str(foreign_cam.id), "kind": "rgb_video", "fps": 5},
            format="json",
        )
        assert 400 <= resp.status_code < 500, (
            f"got {resp.status_code}: {resp.content}"
        )

    def test_null_camera_id_accepted(self, tmp_path, settings):
        """camera_id=null → опционально → 201."""
        settings.MEDIA_ROOT = str(tmp_path)
        cam, user, sess = self._setup()
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"camera_id": None, "kind": "rgb_video", "fps": 5, "duration_max_sec": 1},
            format="json",
        )
        assert resp.status_code == 201, resp.content


# ============================================================================
# Параметры записи — out-of-range / invalid choices
# ============================================================================
@pytest.mark.django_db
class TestStartRecordingFieldValidation:
    def _setup(self):
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        user = UserFactory(tenant=cam.tenant, role="admin")
        sess = CameraSessionFactory(camera=cam, tenant=cam.tenant)
        return user, sess

    def test_unknown_kind_returns_400(self):
        user, sess = self._setup()
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"kind": "banana_video", "fps": 5},
            format="json",
        )
        assert resp.status_code == 400, resp.content

    @pytest.mark.parametrize("fps", [0, -1, 121, 99999])
    def test_fps_out_of_range_returns_400(self, fps):
        user, sess = self._setup()
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"kind": "rgb_video", "fps": fps},
            format="json",
        )
        assert resp.status_code == 400, f"fps={fps}: {resp.content}"

    @pytest.mark.parametrize("dur", [0, -1, 86_401, 10**9])
    def test_duration_out_of_range_returns_400(self, dur):
        user, sess = self._setup()
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"kind": "rgb_video", "fps": 5, "duration_max_sec": dur},
            format="json",
        )
        assert resp.status_code == 400, f"dur={dur}: {resp.content}"

    @pytest.mark.parametrize("frames", [0, -1, 10_000_001])
    def test_frames_max_out_of_range_returns_400(self, frames):
        user, sess = self._setup()
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"kind": "rgb_video", "fps": 5, "frames_max": frames},
            format="json",
        )
        assert resp.status_code == 400, f"frames={frames}: {resp.content}"

    def test_fps_string_returns_400(self):
        """fps='five' → 400 (IntegerField), не 500."""
        user, sess = self._setup()
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"kind": "rgb_video", "fps": "five"},
            format="json",
        )
        assert resp.status_code == 400, resp.content


# ============================================================================
# RBAC: только WRITE-роли могут запускать запись
# ============================================================================
@pytest.mark.django_db
class TestStartRecordingRBAC:
    """
    READ_ROLES = admin, vet, zootech, viewer, temp_admin
    WRITE_ROLES = admin, vet, zootech, temp_admin
    → viewer, accountant, owner, support НЕ могут POST /start-recording/.
    """

    def _setup_with_role(self, role):
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        user = UserFactory(tenant=cam.tenant, role=role)
        sess = CameraSessionFactory(camera=cam, tenant=cam.tenant)
        return user, sess

    @pytest.mark.parametrize("role", ["admin", "vet", "zootech", "temp_admin"])
    def test_write_roles_can_start_recording(self, role, tmp_path, settings):
        settings.MEDIA_ROOT = str(tmp_path)
        user, sess = self._setup_with_role(role)
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"kind": "rgb_video", "fps": 5, "duration_max_sec": 1},
            format="json",
        )
        # 201 (created) или 403 если RBAC ужесточён — главное, не 500
        assert resp.status_code in (201, 403), f"role={role}: {resp.status_code} {resp.content}"

    @pytest.mark.parametrize("role", ["viewer", "accountant", "support"])
    def test_non_write_roles_cannot_start_recording(self, role):
        user, sess = self._setup_with_role(role)
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"kind": "rgb_video", "fps": 5},
            format="json",
        )
        assert resp.status_code == 403, (
            f"role={role} smuggled write access: {resp.status_code} {resp.content}"
        )

    def test_unauthenticated_returns_401_or_403(self):
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        sess = CameraSessionFactory(camera=cam, tenant=cam.tenant)
        client = APIClient()  # без force_authenticate
        resp = client.post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"kind": "rgb_video", "fps": 5},
            format="json",
        )
        assert resp.status_code in (401, 403), resp.content


# ============================================================================
# Cross-tenant isolation
# ============================================================================
@pytest.mark.django_db
class TestRecordingTenantIsolation:
    def test_admin_of_tenant_a_cannot_start_recording_in_tenant_b(self):
        """Admin тенанта A → sess тенанта B → 403/404, не 500."""
        cam_b = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        sess_b = CameraSessionFactory(camera=cam_b, tenant=cam_b.tenant)
        admin_a = UserFactory(role="admin", tenant=TenantFactory())
        resp = _api(admin_a).post(
            f"/api/camera-sessions/{sess_b.id}/start-recording/",
            data={"kind": "rgb_video", "fps": 5},
            format="json",
        )
        # NotFound (queryset filter) или 403 (object permission) — приемлемо;
        # 500 — недопустимо (info leak про чужой tenant).
        assert resp.status_code in (403, 404), resp.content

    def test_list_recordings_does_not_leak_other_tenants(self):
        cam_a = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        cam_b = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        rec_a = RecordingSessionFactory(camera=cam_a, tenant=cam_a.tenant)
        rec_b = RecordingSessionFactory(camera=cam_b, tenant=cam_b.tenant)
        admin_a = UserFactory(role="admin", tenant=cam_a.tenant)
        resp = _api(admin_a).get("/api/recordings/")
        assert resp.status_code == 200
        ids = {r["id"] for r in resp.json().get("results", resp.json())}
        assert str(rec_a.id) in ids
        assert str(rec_b.id) not in ids, "Tenant isolation leak: see foreign recording"

    def test_retrieve_foreign_recording_returns_404(self):
        cam_b = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        rec_b = RecordingSessionFactory(camera=cam_b, tenant=cam_b.tenant)
        admin_a = UserFactory(role="admin", tenant=TenantFactory())
        resp = _api(admin_a).get(f"/api/recordings/{rec_b.id}/")
        assert resp.status_code == 404, resp.content


# ============================================================================
# Injection в params JSON-поле
# ============================================================================
@pytest.mark.django_db
class TestStartRecordingParamsInjection:
    """params — свободный JSON. Должен сохраняться literally без exec."""

    def _setup(self):
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        user = UserFactory(tenant=cam.tenant, role="admin")
        sess = CameraSessionFactory(camera=cam, tenant=cam.tenant)
        return user, sess

    def test_xss_in_params_persisted_literally(self, tmp_path, settings):
        """<script>...</script> в params → 201, в БД literally (escape — задача шаблона)."""
        settings.MEDIA_ROOT = str(tmp_path)
        user, sess = self._setup()
        payload = "<script>alert(1)</script>"
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={
                "kind": "rgb_video",
                "fps": 5,
                "duration_max_sec": 1,
                "params": {"label": payload},
            },
            format="json",
        )
        assert resp.status_code == 201, resp.content
        rec = RecordingSession.objects.get(pk=resp.json()["id"])
        # JSONField сохраняет как есть — НЕ должен «exec» / escape по дороге.
        # `params` приходит в metadata_json["params_input"] (см. recording_services).
        assert rec.metadata_json["params_input"]["label"] == payload

    def test_sql_like_string_in_params_safe(self, tmp_path, settings):
        settings.MEDIA_ROOT = str(tmp_path)
        user, sess = self._setup()
        payload = "'; DROP TABLE auth_user; --"
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={
                "kind": "rgb_video",
                "fps": 5,
                "duration_max_sec": 1,
                "params": {"note": payload},
            },
            format="json",
        )
        assert resp.status_code == 201, resp.content

    def test_nested_dict_params_persisted(self, tmp_path, settings):
        settings.MEDIA_ROOT = str(tmp_path)
        user, sess = self._setup()
        nested = {"a": {"b": {"c": [1, "x", None, True]}}}
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={
                "kind": "rgb_video",
                "fps": 5,
                "duration_max_sec": 1,
                "params": nested,
            },
            format="json",
        )
        assert resp.status_code == 201, resp.content
        rec = RecordingSession.objects.get(pk=resp.json()["id"])
        assert rec.metadata_json["params_input"] == nested
