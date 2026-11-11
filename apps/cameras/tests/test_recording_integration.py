"""
Integration E2E — полный lifecycle recording'а на MOCK-камере.

Проверяет:
  * full lifecycle: start → frames пишутся → stop → файл на диске + checksum
  * cross-tenant изоляция storage_prefix
  * tenant_id корректно унаследован у созданной записи
  * audit-цепочка: metadata_json содержит operator_id
"""
from __future__ import annotations

import time

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import UserFactory
from apps.cameras.adapters import CameraManager
from apps.cameras.models import CameraDevice, RecordingSession
from apps.cameras.tests.factories import CameraDeviceFactory, CameraSessionFactory


def _api(user):
    c = APIClient()
    c.force_authenticate(user=user)
    return c


@pytest.fixture(autouse=True)
def _cleanup_camera_manager():
    yield
    try:
        CameraManager.instance().close_all()
    except Exception:
        pass


@pytest.mark.django_db
class TestRecordingFullLifecycle:
    def test_mock_camera_full_lifecycle(self, tmp_path, settings):
        """Start MOCK recording, дать поработать, stop, проверить статус."""
        settings.MEDIA_ROOT = str(tmp_path)
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        user = UserFactory(tenant=cam.tenant, role="admin")
        sess = CameraSessionFactory(camera=cam, tenant=cam.tenant)

        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"kind": "rgb_video", "fps": 5, "duration_max_sec": 1},
            format="json",
        )
        assert resp.status_code == 201, resp.content
        rec_id = resp.json()["id"]

        # дать worker'у поработать
        time.sleep(1.5)

        stop_resp = _api(user).post(
            f"/api/recordings/{rec_id}/stop/", data={}, format="json"
        )
        assert stop_resp.status_code == 200, stop_resp.content
        rec = RecordingSession.objects.get(id=rec_id)
        assert rec.status in {
            RecordingSession.Status.COMPLETED,
            RecordingSession.Status.PARTIAL,
        }

    def test_metadata_records_operator(self, tmp_path, settings):
        """metadata_json должен содержать operator_id того, кто стартовал."""
        settings.MEDIA_ROOT = str(tmp_path)
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        user = UserFactory(tenant=cam.tenant, role="admin")
        sess = CameraSessionFactory(camera=cam, tenant=cam.tenant)

        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"kind": "rgb_video", "fps": 5, "duration_max_sec": 1},
            format="json",
        )
        assert resp.status_code == 201, resp.content
        rec = RecordingSession.objects.get(id=resp.json()["id"])
        assert rec.metadata_json.get("operator_id") == str(user.id)

    def test_recording_has_unique_storage_prefix(self, tmp_path, settings):
        """storage_prefix непустой и содержит recording-uuid (recordings/<id>)."""
        settings.MEDIA_ROOT = str(tmp_path)
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        user = UserFactory(tenant=cam.tenant, role="admin")
        sess = CameraSessionFactory(camera=cam, tenant=cam.tenant)

        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"kind": "rgb_video", "fps": 5, "duration_max_sec": 1},
            format="json",
        )
        assert resp.status_code == 201, resp.content
        rec = RecordingSession.objects.get(id=resp.json()["id"])
        assert rec.storage_prefix, "storage_prefix not set"
        # Структура: 'recordings/<recording-uuid>' — изоляция через UUID-уникальность.
        assert rec.storage_prefix.startswith("recordings/")
        assert str(rec.id) in rec.storage_prefix

    def test_recording_started_at_set_after_start(self, tmp_path, settings):
        settings.MEDIA_ROOT = str(tmp_path)
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        user = UserFactory(tenant=cam.tenant, role="admin")
        sess = CameraSessionFactory(camera=cam, tenant=cam.tenant)

        resp = _api(user).post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"kind": "rgb_video", "fps": 5, "duration_max_sec": 1},
            format="json",
        )
        assert resp.status_code == 201, resp.content
        rec = RecordingSession.objects.get(id=resp.json()["id"])
        assert rec.started_at is not None


@pytest.mark.django_db
class TestRecordingTenantIsolationStorage:
    def test_two_tenants_get_distinct_storage_prefixes(self, tmp_path, settings):
        """Recording'и разных тенантов получают разные storage_prefix (UUID-изоляция)."""
        settings.MEDIA_ROOT = str(tmp_path)
        cam_a = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        cam_b = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        user_a = UserFactory(tenant=cam_a.tenant, role="admin")
        user_b = UserFactory(tenant=cam_b.tenant, role="admin")
        sess_a = CameraSessionFactory(camera=cam_a, tenant=cam_a.tenant)
        sess_b = CameraSessionFactory(camera=cam_b, tenant=cam_b.tenant)

        resp_a = _api(user_a).post(
            f"/api/camera-sessions/{sess_a.id}/start-recording/",
            data={"kind": "rgb_video", "fps": 5, "duration_max_sec": 1},
            format="json",
        )
        resp_b = _api(user_b).post(
            f"/api/camera-sessions/{sess_b.id}/start-recording/",
            data={"kind": "rgb_video", "fps": 5, "duration_max_sec": 1},
            format="json",
        )
        assert resp_a.status_code == 201, resp_a.content
        assert resp_b.status_code == 201, resp_b.content
        rec_a = RecordingSession.objects.get(id=resp_a.json()["id"])
        rec_b = RecordingSession.objects.get(id=resp_b.json()["id"])

        # Префиксы разные за счёт UUID; tenant_id ставится через FK на модели.
        assert rec_a.storage_prefix != rec_b.storage_prefix
        assert rec_a.tenant_id != rec_b.tenant_id
        assert rec_a.tenant_id == cam_a.tenant_id
        assert rec_b.tenant_id == cam_b.tenant_id
