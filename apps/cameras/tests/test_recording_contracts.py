"""
API contracts matrix для recording endpoints.

Параметризация (endpoint × HTTP method × role) → ожидаемый статус.
Цель — поймать:
  * Endpoint забыл permission_class → не-WRITE роль смогла POST.
  * 500 вместо 4xx (info leak о структуре БД / стек).
  * 401 вместо 403 для авторизованных (DDoS на /login).
"""
from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import UserFactory
from apps.cameras.models import CameraDevice
from apps.cameras.tests.factories import (
    CameraDeviceFactory,
    CameraSessionFactory,
    RecordingSessionFactory,
)


def _api(user):
    c = APIClient()
    c.force_authenticate(user=user)
    return c


WRITE_ROLES = ["admin", "owner", "vet", "zootech", "temp_admin"]
READ_ONLY_ROLES = ["viewer"]
NO_ACCESS_ROLES = ["accountant", "support"]


@pytest.mark.django_db
class TestRecordingEndpointsRBACMatrix:
    """
    Для каждой пары (endpoint, role) подтвердить ожидаемый статус.
    Конкретные ожидания:
      * /api/recordings/ GET — READ_ROLES (вкл. viewer) → 200; NO_ACCESS → 403.
      * /api/recordings/{id}/ GET — то же.
      * /api/camera-sessions/{sid}/start-recording/ POST — WRITE_ROLES → 201/4xx; READ-only/NO_ACCESS → 403.
      * /api/recordings/{id}/stop/ POST — WRITE_ROLES → 200/4xx; READ-only/NO_ACCESS → 403.
    """

    def _new_setup(self, role: str, tmp_path=None, settings_obj=None):
        if tmp_path is not None and settings_obj is not None:
            settings_obj.MEDIA_ROOT = str(tmp_path)
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        user = UserFactory(tenant=cam.tenant, role=role)
        sess = CameraSessionFactory(camera=cam, tenant=cam.tenant)
        rec = RecordingSessionFactory(camera=cam, tenant=cam.tenant)
        return cam, user, sess, rec

    @pytest.mark.parametrize("role", WRITE_ROLES + READ_ONLY_ROLES)
    def test_list_recordings_read_roles_get_200(self, role):
        cam, user, sess, rec = self._new_setup(role)
        resp = _api(user).get("/api/recordings/")
        assert resp.status_code == 200, f"role={role}: {resp.status_code} {resp.content}"

    @pytest.mark.parametrize("role", NO_ACCESS_ROLES)
    def test_list_recordings_no_access_roles_get_403(self, role):
        cam, user, sess, rec = self._new_setup(role)
        resp = _api(user).get("/api/recordings/")
        assert resp.status_code == 403, f"role={role}: {resp.status_code} {resp.content}"

    @pytest.mark.parametrize("role", WRITE_ROLES + READ_ONLY_ROLES)
    def test_retrieve_recording_read_roles_get_200(self, role):
        cam, user, sess, rec = self._new_setup(role)
        resp = _api(user).get(f"/api/recordings/{rec.id}/")
        assert resp.status_code == 200, f"role={role}: {resp.status_code} {resp.content}"

    @pytest.mark.parametrize("role", NO_ACCESS_ROLES)
    def test_retrieve_recording_no_access_roles_get_403(self, role):
        cam, user, sess, rec = self._new_setup(role)
        resp = _api(user).get(f"/api/recordings/{rec.id}/")
        assert resp.status_code == 403, f"role={role}: {resp.status_code} {resp.content}"

    @pytest.mark.parametrize("role", READ_ONLY_ROLES + NO_ACCESS_ROLES)
    def test_start_recording_non_write_roles_get_403(self, role):
        cam, user, sess, rec = self._new_setup(role)
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"kind": "rgb_video", "fps": 5},
            format="json",
        )
        assert resp.status_code == 403, (
            f"role={role}: {resp.status_code} {resp.content}"
        )

    @pytest.mark.parametrize("role", READ_ONLY_ROLES + NO_ACCESS_ROLES)
    def test_stop_recording_non_write_roles_get_403(self, role):
        cam, user, sess, rec = self._new_setup(role)
        resp = _api(user).post(
            f"/api/recordings/{rec.id}/stop/", data={}, format="json"
        )
        # 403 (no write) или 404 (object permission tenant). 200/500 — провал.
        assert resp.status_code in (403, 404), (
            f"role={role}: {resp.status_code} {resp.content}"
        )

    def test_anonymous_get_recordings_401_or_403(self):
        resp = APIClient().get("/api/recordings/")
        assert resp.status_code in (401, 403), resp.content

    def test_anonymous_post_start_recording_401_or_403(self):
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        sess = CameraSessionFactory(camera=cam, tenant=cam.tenant)
        resp = APIClient().post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"kind": "rgb_video", "fps": 5},
            format="json",
        )
        assert resp.status_code in (401, 403), resp.content


@pytest.mark.django_db
class TestNoFiveXxOnAdversarialInputs:
    """Ни один adversarial вход не должен возвращать 5xx (info leak)."""

    def _setup(self):
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        user = UserFactory(tenant=cam.tenant, role="admin")
        sess = CameraSessionFactory(camera=cam, tenant=cam.tenant)
        return user, sess

    @pytest.mark.parametrize("camera_id", [
        "not-a-uuid",
        "00000000-0000-0000-0000-000000000000",  # nil UUID
        "ffffffff-ffff-ffff-ffff-ffffffffffff",  # max UUID
        "'; DROP TABLE auth_user; --",
        "<script>alert(1)</script>",
        "\x00\x01\x02",
    ])
    def test_camera_id_adversarial_no_5xx(self, camera_id):
        user, sess = self._setup()
        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"camera_id": camera_id, "kind": "rgb_video", "fps": 5},
            format="json",
        )
        assert resp.status_code < 500, (
            f"camera_id={camera_id!r}: {resp.status_code} {resp.content}"
        )

    @pytest.mark.parametrize("sess_id", [
        "not-a-uuid",
        "00000000-0000-0000-0000-000000000000",
        "../etc/passwd",
        "<script>",
    ])
    def test_session_id_in_url_no_5xx(self, sess_id):
        user, _ = self._setup()
        resp = _api(user).post(
            f"/api/camera-sessions/{sess_id}/start-recording/",
            data={"kind": "rgb_video", "fps": 5},
            format="json",
        )
        assert resp.status_code < 500, (
            f"sess_id={sess_id!r}: {resp.status_code} {resp.content}"
        )

    @pytest.mark.parametrize("rec_id", [
        "not-a-uuid",
        "00000000-0000-0000-0000-000000000000",
        "%2e%2e%2fadmin",
    ])
    def test_stop_recording_id_in_url_no_5xx(self, rec_id):
        user, _ = self._setup()
        resp = _api(user).post(
            f"/api/recordings/{rec_id}/stop/", data={}, format="json"
        )
        assert resp.status_code < 500, (
            f"rec_id={rec_id!r}: {resp.status_code} {resp.content}"
        )
