"""
Сервисы записи: изоляция хозяйств, ошибки SDK/адаптера, финализация записи
и мультикамерные сессии с частичными сбоями. Адаптер камеры подменён.
"""
import threading
from types import SimpleNamespace
from unittest import mock

import pytest

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras import recording_services as rs
from apps.cameras import storage
from apps.cameras.adapters import CameraError, NotSupportedError, SdkUnavailableError
from apps.cameras.models import MultiCameraSession, MultiCameraSessionDevice, RecordingSession
from apps.cameras.tests.factories import (
    CameraDeviceFactory,
    CameraSessionFactory,
    MultiCameraSessionFactory,
    RecordingSessionFactory,
)
from apps.core.tests.factories import LocationFactory

pytestmark = pytest.mark.django_db
MANAGER = SimpleNamespace(get_lock=lambda kind, serial: threading.Lock())


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")


class FakeAdapter:
    def __init__(self, start_error=None, stop_error=None, result=None):
        self.start_error = start_error
        self.stop_error = stop_error
        self.result = result or {"status": "completed", "frames_count": 3}

    def start_recording(self, fps, params):
        if self.start_error:
            raise self.start_error
        return {"recording_id": "w-1"}

    def stop_recording(self, worker_id):
        if self.stop_error:
            raise self.stop_error
        return self.result


def adapter(**kw):
    return mock.patch.object(rs, "get_adapter_for", return_value=FakeAdapter(**kw))


@pytest.fixture
def env():
    tenant = TenantFactory()
    return SimpleNamespace(tenant=tenant, user=UserFactory(tenant=tenant, role="admin"),
                           camera=CameraDeviceFactory(tenant=tenant))


def start(env, **kw):
    return rs.start_recording_session(tenant=env.tenant, camera=env.camera, operator=env.user, manager=MANAGER,
                                      **kw)


class TestStartRecording:
    def test_tenant_and_kind_validation(self, env):
        other = TenantFactory()
        with pytest.raises(ValueError):
            rs.start_recording_session(tenant=other, camera=env.camera, operator=env.user)
        with pytest.raises(ValueError):
            start(env, camera_session=CameraSessionFactory())
        with pytest.raises(ValueError):
            start(env, multi_session=MultiCameraSessionFactory())
        with pytest.raises(ValueError):
            start(env, kind="thermal")

    @pytest.mark.parametrize("patch,error", [
        ({"side_effect": SdkUnavailableError("no sdk")}, SdkUnavailableError),
        ({"return_value": FakeAdapter(start_error=NotSupportedError("rgb only"))}, NotSupportedError),
    ])
    def test_adapter_errors_roll_back_record(self, env, patch, error):
        with mock.patch.object(rs, "get_adapter_for", **patch), pytest.raises(error):
            start(env)
        assert not RecordingSession.objects.exists()

    def test_manifest_failure_is_not_fatal(self, env):
        with adapter(), mock.patch.object(storage, "write_recording_manifest", side_effect=OSError("disk")):
            rec = start(env)
        assert rec.status == RecordingSession.Status.RUNNING and rec.manifest_path == ""


class TestStopRecording:
    def test_not_running_is_noop(self, env):
        rec = RecordingSessionFactory(tenant=env.tenant, camera=env.camera, status=RecordingSession.Status.COMPLETED)
        assert rs.stop_recording_session(rec, manager=MANAGER).status == RecordingSession.Status.COMPLETED

    def test_camera_error(self, env):
        with adapter(stop_error=CameraError("usb reset")):
            rec = start(env)
            rec = rs.stop_recording_session(rec, manager=MANAGER)
        assert rec.status == RecordingSession.Status.FAILED and rec.error_message == "usb reset"

    def test_cancel_after_completion(self, env):
        with adapter():
            rec = rs.cancel_recording_session(start(env), manager=MANAGER)
        assert rec.status == RecordingSession.Status.CANCELLED

    def test_ingest_errors_depth_dir_and_error_text(self, env):
        result = {"status": "partial", "depth_dir": "depth", "rgb_path": "rgb.mp4", "error": "dropped frames"}
        with adapter(result=result), \
                mock.patch.object(storage, "ingest_recording_files_into_storage", side_effect=OSError("io")), \
                mock.patch.object(storage, "read_bytes", side_effect=OSError("gone")):
            rec = rs.stop_recording_session(start(env), manager=MANAGER)
        assert rec.depth_dir_path.endswith("/depth")
        # файлы не выгружены — запись не может считаться готовой (F-020)
        assert rec.status == RecordingSession.Status.FAILED
        assert "io" in rec.error_message and rec.metadata_json["upload_pending"] is True

    def test_upload_failure_then_retry(self, env, client):
        result = {"status": "completed", "frames_count": 3}
        with adapter(result=result),                 mock.patch.object(storage, "ingest_recording_files_into_storage",
                                  side_effect=storage.RecordingUploadError("s3 down")):
            rec = rs.stop_recording_session(start(env), manager=MANAGER)
        assert rec.status == RecordingSession.Status.FAILED and rec.metadata_json["upload_pending"]
        url = f"/cameras/recordings/{rec.id}/"
        client.force_login(env.user)
        assert "Повторить выгрузку" in client.get(url).content.decode()
        with mock.patch.object(storage, "ingest_recording_files_into_storage", side_effect=OSError("again")):
            assert client.post(url).status_code == 302
        rec.refresh_from_db()
        assert rec.metadata_json["upload_pending"] and rec.status == RecordingSession.Status.FAILED
        with mock.patch.object(storage, "ingest_recording_files_into_storage", return_value={"rgb.mp4": "x"}):
            assert client.post(url).status_code == 302
        rec.refresh_from_db()
        assert rec.status == RecordingSession.Status.COMPLETED
        assert rec.error_message == "" and rec.metadata_json["upload_pending"] is False
        assert rs.retry_recording_upload(rec) is rec  # повтор без ожидающей выгрузки ничего не делает

    def test_retry_upload_other_tenant_forbidden(self, env, client):
        rec = RecordingSessionFactory(tenant=env.tenant, camera=env.camera)
        other = UserFactory(tenant=TenantFactory(), role="admin")
        client.force_login(other)
        assert client.post(f"/cameras/recordings/{rec.id}/").status_code == 403

    def test_multi_link_update(self, env):
        multi = MultiCameraSessionFactory(tenant=env.tenant)
        with adapter(result={"status": "failed", "error": "sensor"}):
            rec = start(env, multi_session=multi)
            link = MultiCameraSessionDevice.objects.create(tenant=env.tenant, multi_session=multi,
                                                           camera=env.camera, recording=rec)
            rs.stop_recording_session(rec, manager=MANAGER)
        link.refresh_from_db()
        assert link.status == MultiCameraSessionDevice.Status.FAILED and link.error_message == "sensor"

    def test_multi_link_update_failure_is_logged(self, env):
        multi = MultiCameraSessionFactory(tenant=env.tenant)
        with adapter(), mock.patch.object(MultiCameraSessionDevice.objects, "filter",
                                          side_effect=RuntimeError("db")):
            rec = rs.stop_recording_session(start(env, multi_session=multi), manager=MANAGER)
        assert rec.status == RecordingSession.Status.COMPLETED


class TestMultiCamera:
    def _start(self, env, cameras, **kw):
        return rs.start_multi_camera_session(tenant=env.tenant, cameras=cameras, operator=env.user,
                                             manager=MANAGER, **kw)

    def test_validation(self, env):
        with pytest.raises(ValueError):
            self._start(env, [])
        with pytest.raises(ValueError):
            self._start(env, [CameraDeviceFactory()])
        with pytest.raises(ValueError):
            self._start(env, [env.camera], species=SimpleNamespace(tenant_id=TenantFactory().id))
        with pytest.raises(ValueError):
            self._start(env, [env.camera], location=LocationFactory())

    def test_all_fail_and_manifest_error(self, env):
        with mock.patch.object(rs, "get_adapter_for", side_effect=SdkUnavailableError("no sdk")), \
                mock.patch.object(storage, "write_multi_camera_manifest", side_effect=OSError("disk")):
            multi = self._start(env, [env.camera], sync_mode="laser")
        assert multi.status == MultiCameraSession.Status.FAILED
        assert multi.sync_mode == MultiCameraSession.SyncMode.SOFTWARE

    def test_partial_start_and_stop(self, env):
        second = CameraDeviceFactory(tenant=env.tenant)
        adapters = {env.camera.id: FakeAdapter(result={"status": "partial"}),
                    second.id: FakeAdapter(start_error=NotSupportedError("no"))}
        with mock.patch.object(rs, "get_adapter_for", side_effect=lambda cam, manager: adapters[cam.id]):
            multi = self._start(env, [env.camera, second])
            assert multi.status == MultiCameraSession.Status.RUNNING
            multi = rs.stop_multi_camera_session(multi, manager=MANAGER)
        assert multi.status == MultiCameraSession.Status.PARTIAL and "partial" in multi.error_message
        assert rs.stop_multi_camera_session(multi, manager=MANAGER) is multi  # уже завершена

    def test_stop_failed_and_errors(self, env):
        second = CameraDeviceFactory(tenant=env.tenant)
        adapters = {env.camera.id: FakeAdapter(result={"status": "failed", "error": "x"}),
                    second.id: FakeAdapter()}
        with mock.patch.object(rs, "get_adapter_for", side_effect=lambda cam, manager: adapters[cam.id]):
            multi = self._start(env, [env.camera, second])
            with mock.patch.object(storage, "write_multi_camera_manifest", side_effect=OSError("disk")), \
                    mock.patch.object(rs, "stop_recording_session",
                                      side_effect=[RecordingSession(status=RecordingSession.Status.FAILED,
                                                                    error_message="x"),
                                                   RuntimeError("boom")]):
                multi = rs.stop_multi_camera_session(multi, manager=MANAGER)
        assert multi.status == MultiCameraSession.Status.FAILED
        assert "failed — x" in multi.error_message and "stop error boom" in multi.error_message

    def test_stop_with_missing_recording(self, env):
        multi = MultiCameraSessionFactory(tenant=env.tenant, status=MultiCameraSession.Status.RUNNING)
        MultiCameraSessionDevice.objects.create(tenant=env.tenant, multi_session=multi, camera=env.camera)
        multi = rs.stop_multi_camera_session(multi, manager=MANAGER)
        assert multi.status == MultiCameraSession.Status.FAILED
        assert MultiCameraSessionDevice.objects.get().error_message == "No recording attached."

    def test_all_completed(self, env):
        with adapter():
            multi = self._start(env, [env.camera])
            multi = rs.stop_multi_camera_session(multi, manager=MANAGER)
        assert multi.status == MultiCameraSession.Status.COMPLETED and multi.error_message == ""
