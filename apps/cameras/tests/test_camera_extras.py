"""
Дополнительные функции камер:
    - OpenCVCameraAdapter & RTSPCameraAdapter (graceful without cv2).
    - GenericRecordingWorker (mock camera).
    - RecordingSession / MultiCameraSession models.
    - recording_services + storage расширения (PLY binary, XYZ, recording manifest).
    - REST API endpoints для recording / multi-camera.

CI-режим: pyrealsense2/pyzed/реальные камеры недоступны. Все тесты используют
MockCameraAdapter или monkeypatch.
"""
from __future__ import annotations

import json
import time

import numpy as np
import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras import storage
from apps.cameras.adapters import (
    GenericRecordingWorker,
    MockCameraAdapter,
    OpenCVCameraAdapter,
    RTSPCameraAdapter,
    SdkUnavailableError,
    get_adapter_class,
)
from apps.cameras.models import (
    CameraDevice,
    MultiCameraSession,
    MultiCameraSessionDevice,
    RecordingSession,
)
from apps.cameras.tests.factories import (
    CameraDeviceFactory,
    CameraSessionFactory,
    MultiCameraSessionFactory,
)


# ============================================================================
# Adapters: OpenCV / RTSP graceful degradation
# ============================================================================
class TestOpenCVAdapterGraceful:
    def test_kind_registered(self):
        assert get_adapter_class("webcam") is OpenCVCameraAdapter

    def test_is_sdk_available_returns_bool(self):
        assert isinstance(OpenCVCameraAdapter.is_sdk_available(), bool)

    def test_list_devices_returns_list(self):
        result = OpenCVCameraAdapter.list_devices()
        assert isinstance(result, list)
        # На CI без камер должен быть пустой список или маленький.

    def test_open_without_cv2_raises(self, monkeypatch):
        monkeypatch.setattr(
            "apps.cameras.adapters.opencv_webcam._try_import_cv2", lambda: None,
        )
        adapter = OpenCVCameraAdapter()
        with pytest.raises(SdkUnavailableError):
            adapter.open_camera()

    def test_depth_not_supported(self):
        from apps.cameras.adapters import NotSupportedError

        adapter = OpenCVCameraAdapter()
        with pytest.raises(NotSupportedError):
            adapter.capture_depth()
        with pytest.raises(NotSupportedError):
            adapter.capture_point_cloud_raw()


class TestRTSPAdapterGraceful:
    def test_kind_registered(self):
        assert get_adapter_class("rtsp") is RTSPCameraAdapter

    def test_list_devices_empty(self):
        # RTSP discovery невозможен без ONVIF — всегда [].
        assert RTSPCameraAdapter.list_devices() == []

    def test_open_without_url_raises(self):
        from apps.cameras.adapters import CameraError

        adapter = RTSPCameraAdapter()
        with pytest.raises((CameraError, SdkUnavailableError)):
            adapter.open_camera()

    def test_open_without_cv2_raises(self, monkeypatch):
        monkeypatch.setattr(
            "apps.cameras.adapters.rtsp._try_import_cv2", lambda: None,
        )
        adapter = RTSPCameraAdapter(config={"url": "rtsp://example/x"})
        with pytest.raises(SdkUnavailableError):
            adapter.open_camera()


# ============================================================================
# GenericRecordingWorker on Mock
# ============================================================================
class TestRecordingWorkerOnMock:
    def test_short_recording_rgb(self, tmp_path):
        adapter = MockCameraAdapter(config={"resolution": (160, 120)})
        adapter.open_camera()
        worker = GenericRecordingWorker(
            adapter,
            storage_root=str(tmp_path),
            fps=10,
            kind="rgb_video",
            duration_max_sec=1.5,
        )
        worker.start()
        time.sleep(2.0)  # дать время записать
        result = worker.stop()
        assert result.status in {"completed", "partial"}
        assert result.frames_count >= 5
        # manifest должен быть на диске.
        assert (tmp_path / "manifest.json").exists()
        manifest = json.loads((tmp_path / "manifest.json").read_text())
        assert manifest["status"] in {"completed", "partial"}
        assert manifest["frames_count"] >= 5

    def test_recording_depth(self, tmp_path):
        adapter = MockCameraAdapter(config={"resolution": (160, 120)})
        worker = GenericRecordingWorker(
            adapter,
            storage_root=str(tmp_path),
            fps=10,
            kind="depth_video",
            duration_max_sec=1.0,
        )
        worker.start()
        time.sleep(1.5)
        result = worker.stop()
        assert result.depth_frames_count >= 3
        depth_dir = tmp_path / "depth_frames"
        assert depth_dir.exists()
        npy_files = list(depth_dir.glob("*.npy"))
        assert len(npy_files) >= 3
        # index.json создан
        assert (depth_dir / "index.json").exists()

    def test_recording_synchronized(self, tmp_path):
        adapter = MockCameraAdapter(config={"resolution": (160, 120)})
        worker = GenericRecordingWorker(
            adapter,
            storage_root=str(tmp_path),
            fps=10,
            kind="rgb_plus_depth",
            duration_max_sec=1.0,
        )
        worker.start()
        time.sleep(1.5)
        result = worker.stop()
        # Должны быть и RGB-кадры, и Depth.
        assert result.rgb_frames_count >= 3
        assert result.depth_frames_count >= 3

    def test_frames_max_limit(self, tmp_path):
        adapter = MockCameraAdapter(config={"resolution": (160, 120)})
        worker = GenericRecordingWorker(
            adapter,
            storage_root=str(tmp_path),
            fps=30,
            kind="rgb_video",
            frames_max=4,
        )
        worker.start()
        time.sleep(1.5)
        result = worker.stop()
        # frames_count примерно равен frames_max (может быть чуть больше из-за timing).
        assert result.frames_count <= 6


# ============================================================================
# Storage расширения: PLY binary, XYZ, recording_prefix, multi_camera_prefix
# ============================================================================
class TestPlyBinaryRoundtrip:
    def test_encode_decode_xyz_only(self):
        pts = np.array([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]], dtype=np.float32)
        data = storage.encode_ply_binary(pts)
        pts2, cols2, nrm2 = storage.decode_ply_binary(data)
        assert pts2.shape == pts.shape
        np.testing.assert_allclose(pts2, pts, atol=1e-6)
        assert cols2 is None
        assert nrm2 is None

    def test_encode_decode_with_colors(self):
        pts = np.random.rand(50, 3).astype(np.float32)
        cols = (np.random.rand(50, 3) * 255).astype(np.uint8)
        data = storage.encode_ply_binary(pts, colors=cols)
        pts2, cols2, _ = storage.decode_ply_binary(data)
        assert pts2.shape == pts.shape
        assert cols2 is not None
        np.testing.assert_array_equal(cols2, cols)

    def test_universal_decode_ply_ascii(self):
        pts = np.array([[0.0, 0.0, 1.0]], dtype=np.float32)
        ascii_data = storage.encode_ply_ascii(pts)
        out, _, _ = storage.decode_ply(ascii_data)
        np.testing.assert_allclose(out, pts, atol=1e-6)

    def test_universal_decode_ply_binary(self):
        pts = np.array([[1.0, 2.0, 3.0]], dtype=np.float32)
        bin_data = storage.encode_ply_binary(pts)
        out, _, _ = storage.decode_ply(bin_data)
        np.testing.assert_allclose(out, pts, atol=1e-6)


class TestXyzRoundtrip:
    def test_encode_decode(self):
        pts = np.array([[1.5, -2.0, 3.25]], dtype=np.float32)
        cols = np.array([[10, 20, 30]], dtype=np.uint8)
        data = storage.encode_xyz(pts, colors=cols)
        text = data.decode("ascii")
        assert "1.500000 -2.000000 3.250000 10 20 30" in text
        pts2, cols2 = storage.decode_xyz(data)
        np.testing.assert_allclose(pts2, pts, atol=1e-6)
        np.testing.assert_array_equal(cols2, cols)


class TestRecordingPrefix:
    def test_recording_prefix(self):
        rec_id = "11111111-2222-3333-4444-555555555555"
        prefix = storage.recording_prefix(rec_id)
        assert prefix == f"recordings/{rec_id}"

    def test_multi_camera_session_prefix(self):
        ms_id = "aaaa1111-2222-3333-4444-555555555555"
        cam_id = "bbbb1111-2222-3333-4444-555555555555"
        assert storage.multi_camera_session_prefix(ms_id) == f"multi_camera_sessions/{ms_id}"
        assert (
            storage.multi_camera_device_prefix(ms_id, cam_id)
            == f"multi_camera_sessions/{ms_id}/devices/{cam_id}"
        )


# ============================================================================
# Models
# ============================================================================
@pytest.mark.django_db
class TestRecordingSessionModel:
    def test_create_with_defaults(self):
        cam = CameraDeviceFactory()
        rec = RecordingSession.objects.create(
            tenant=cam.tenant,
            camera=cam,
            kind=RecordingSession.Kind.RGB_VIDEO,
        )
        assert rec.id is not None
        assert rec.status == RecordingSession.Status.PENDING
        # storage_prefix автогенерируется.
        assert rec.storage_prefix == f"recordings/{rec.id}"

    def test_tenant_mismatch_raises(self):
        cam = CameraDeviceFactory()
        other_tenant = TenantFactory()
        rec = RecordingSession(
            tenant=other_tenant,
            camera=cam,
            kind=RecordingSession.Kind.RGB_VIDEO,
        )
        from django.core.exceptions import ValidationError

        with pytest.raises(ValidationError):
            rec.full_clean()


@pytest.mark.django_db
class TestMultiCameraSessionModel:
    def test_create_and_link_devices(self):
        cam1 = CameraDeviceFactory()
        cam2 = CameraDeviceFactory(tenant=cam1.tenant)
        multi = MultiCameraSessionFactory(tenant=cam1.tenant)
        link1 = MultiCameraSessionDevice.objects.create(
            tenant=cam1.tenant,
            multi_session=multi,
            camera=cam1,
        )
        MultiCameraSessionDevice.objects.create(
            tenant=cam1.tenant,
            multi_session=multi,
            camera=cam2,
        )
        assert multi.devices.count() == 2
        assert link1.status == MultiCameraSessionDevice.Status.PENDING

    def test_unique_device_per_session(self):
        from django.db import IntegrityError

        multi = MultiCameraSessionFactory()
        cam = CameraDeviceFactory(tenant=multi.tenant)
        MultiCameraSessionDevice.objects.create(
            tenant=multi.tenant, multi_session=multi, camera=cam,
        )
        with pytest.raises(IntegrityError):
            MultiCameraSessionDevice.objects.create(
                tenant=multi.tenant, multi_session=multi, camera=cam,
            )

    def test_storage_prefix_autogenerated(self):
        multi = MultiCameraSessionFactory()
        assert multi.storage_prefix == f"multi_camera_sessions/{multi.id}"


# ============================================================================
# recording_services
# ============================================================================
@pytest.mark.django_db
class TestRecordingServices:
    def test_start_and_stop_recording(self, tmp_path, settings):
        # Перенаправляем MEDIA_ROOT во временный каталог.
        settings.MEDIA_ROOT = str(tmp_path)
        from apps.cameras import recording_services
        from apps.cameras.adapters import CameraManager

        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        op = UserFactory(tenant=cam.tenant)

        rec = recording_services.start_recording_session(
            tenant=cam.tenant,
            camera=cam,
            operator=op,
            kind="rgb_video",
            fps=10,
            duration_max_sec=1,
        )
        assert rec.status == RecordingSession.Status.RUNNING
        time.sleep(1.5)
        rec = recording_services.stop_recording_session(rec)
        assert rec.status in {
            RecordingSession.Status.COMPLETED,
            RecordingSession.Status.PARTIAL,
        }
        assert rec.frames_count > 0
        # cleanup
        CameraManager.instance().close_all()

    def test_multi_camera_session_lifecycle(self, tmp_path, settings):
        settings.MEDIA_ROOT = str(tmp_path)
        from apps.cameras import recording_services
        from apps.cameras.adapters import CameraManager

        tenant = TenantFactory()
        cam1 = CameraDeviceFactory(
            tenant=tenant,
            kind=CameraDevice.Kind.MOCK,
            serial_number="multi-test-1",
        )
        cam2 = CameraDeviceFactory(
            tenant=tenant,
            kind=CameraDevice.Kind.MOCK,
            serial_number="multi-test-2",
        )
        op = UserFactory(tenant=tenant)

        multi = recording_services.start_multi_camera_session(
            tenant=tenant,
            cameras=[cam1, cam2],
            operator=op,
            kind="rgb_video",
            fps=10,
            duration_max_sec=1,
        )
        assert multi.status == MultiCameraSession.Status.RUNNING
        assert multi.devices.count() == 2

        time.sleep(1.5)
        multi = recording_services.stop_multi_camera_session(multi)
        # Должны иметь два recording'а.
        recordings = RecordingSession.objects.filter(multi_session=multi)
        assert recordings.count() == 2
        for rec in recordings:
            assert rec.status in {
                RecordingSession.Status.COMPLETED,
                RecordingSession.Status.PARTIAL,
            }
            assert rec.frames_count > 0
        # manifest сохранён.
        manifest = storage.read_multi_camera_manifest(multi.storage_prefix)
        assert manifest is not None
        assert manifest["status"] in {"completed", "partial"}
        assert len(manifest["devices"]) == 2

        CameraManager.instance().close_all()


# ============================================================================
# REST API
# ============================================================================
@pytest.mark.django_db
class TestRecordingApi:
    def _client(self, user):
        c = APIClient()
        c.force_authenticate(user=user)
        # tenant middleware (через user.tenant).
        return c

    def test_start_recording_via_camera_session(self, tmp_path, settings):
        settings.MEDIA_ROOT = str(tmp_path)
        from apps.cameras.adapters import CameraManager

        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        user = UserFactory(tenant=cam.tenant, role="admin")
        sess = CameraSessionFactory(camera=cam, tenant=cam.tenant)

        client = self._client(user)
        resp = client.post(
            f"/api/camera-sessions/{sess.id}/start-recording/",
            data={"kind": "rgb_video", "fps": 5, "duration_max_sec": 1},
            format="json",
        )
        assert resp.status_code == 201, resp.json()
        rec_id = resp.json()["id"]
        assert RecordingSession.objects.filter(id=rec_id).exists()

        time.sleep(1.5)
        stop_resp = client.post(f"/api/recordings/{rec_id}/stop/", data={}, format="json")
        assert stop_resp.status_code == 200
        rec = RecordingSession.objects.get(id=rec_id)
        assert rec.status in {
            RecordingSession.Status.COMPLETED,
            RecordingSession.Status.PARTIAL,
        }
        CameraManager.instance().close_all()

    def test_recordings_list_filtered_by_tenant(self):
        from apps.accounts.tests.factories import TenantFactory

        cam_a = CameraDeviceFactory()
        cam_b = CameraDeviceFactory(tenant=TenantFactory())
        user_a = UserFactory(tenant=cam_a.tenant, role="admin")

        RecordingSession.objects.create(tenant=cam_a.tenant, camera=cam_a)
        RecordingSession.objects.create(tenant=cam_b.tenant, camera=cam_b)

        c = self._client(user_a)
        r = c.get("/api/recordings/")
        assert r.status_code == 200
        data = r.json()
        results = data.get("results", data)
        # tenant-A видит только своё.
        assert all(item.get("camera") == str(cam_a.id) for item in results)
