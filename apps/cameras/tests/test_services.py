"""Integration-тесты apps.cameras.services."""

import pytest

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras import services
from apps.cameras.adapters import CameraManager
from apps.cameras.models import CameraDevice, CameraSession, Capture, PointCloud
from apps.cameras.tests.factories import CameraDeviceFactory
from apps.core.tests.factories import SpeciesFactory

pytestmark = pytest.mark.django_db


class TestStartFinishSession:
    def test_start_session_creates_running(self):
        t = TenantFactory()
        user = UserFactory(tenant=t)
        cam = CameraDeviceFactory(tenant=t)
        sp = SpeciesFactory()
        s = services.start_session(
            tenant=t, camera=cam, operator=user, species=sp, name="Test",
        )
        assert s.status == CameraSession.Status.RUNNING
        assert s.started_at is not None
        assert s.operator == user

    def test_start_session_wrong_tenant(self):
        t1 = TenantFactory()
        t2 = TenantFactory()
        user = UserFactory(tenant=t1)
        cam_in_t2 = CameraDeviceFactory(tenant=t2)
        with pytest.raises(ValueError):
            services.start_session(tenant=t1, camera=cam_in_t2, operator=user)

    def test_finish_session(self):
        t = TenantFactory()
        user = UserFactory(tenant=t)
        cam = CameraDeviceFactory(tenant=t)
        sp = SpeciesFactory()
        s = services.start_session(tenant=t, camera=cam, operator=user, species=sp)
        services.finish_session(s, status=CameraSession.Status.COMPLETED)
        s.refresh_from_db()
        assert s.status == CameraSession.Status.COMPLETED
        assert s.finished_at is not None


class TestCaptureRecording:
    def setup_method(self):
        # Используем mock-камеру с фиксированной маленькой резолюцией для скорости.
        self.tenant = None
        self.user = None
        self.session = None
        self.manager = CameraManager()

    def _bootstrap(self):
        t = TenantFactory()
        user = UserFactory(tenant=t)
        sp = SpeciesFactory()
        cam = CameraDeviceFactory(
            tenant=t,
            kind=CameraDevice.Kind.MOCK,
            serial_number="cam-test-svc",
            config_json={"resolution": (160, 120)},
        )
        s = services.start_session(tenant=t, camera=cam, operator=user, species=sp)
        return t, user, sp, cam, s

    def teardown_method(self):
        # Подчистить за собой адаптеры от менеджера.
        for slot in list(CameraManager.instance().list_open()):
            CameraManager.instance().close(slot["kind"], slot["serial"])

    def test_capture_rgb_creates_capture(self):
        t, user, sp, cam, s = self._bootstrap()
        cap = services.capture_rgb_for_session(session=s, manager=self.manager)
        assert cap.kind == Capture.Kind.RGB
        assert cap.is_mock is True
        assert cap.file_path.endswith(".png")
        assert cap.size_bytes > 0
        assert cap.checksum_sha256
        assert cap.width == 160
        assert cap.height == 120

    def test_capture_depth_npy(self):
        t, user, sp, cam, s = self._bootstrap()
        cap = services.capture_depth_for_session(session=s, manager=self.manager)
        assert cap.kind == Capture.Kind.DEPTH
        assert cap.file_format == "npy"

    def test_capture_point_map(self):
        t, user, sp, cam, s = self._bootstrap()
        cap = services.capture_point_map_for_session(session=s, manager=self.manager)
        assert cap.kind == Capture.Kind.POINT_MAP

    def test_capture_raw_point_cloud(self):
        t, user, sp, cam, s = self._bootstrap()
        pc = services.capture_raw_point_cloud_for_session(session=s, manager=self.manager)
        assert pc.kind == PointCloud.Kind.RAW
        assert pc.file_format == PointCloud.Format.PLY
        assert pc.is_mock is True
        assert (pc.num_points or 0) > 0


class TestReconstruction:
    def test_reconstruct_raw_point_cloud(self):
        t = TenantFactory()
        user = UserFactory(tenant=t)
        sp = SpeciesFactory()
        cam = CameraDeviceFactory(
            tenant=t,
            kind=CameraDevice.Kind.MOCK,
            serial_number="cam-test-rec",
            config_json={"resolution": (160, 120)},
        )
        s = services.start_session(tenant=t, camera=cam, operator=user, species=sp)
        manager = CameraManager()
        try:
            raw = services.capture_raw_point_cloud_for_session(session=s, manager=manager)
            rec = services.reconstruct_point_cloud(raw_cloud=raw, voxel_size_m=0.05)
            assert rec.kind == PointCloud.Kind.RECONSTRUCTED
            assert rec.parent_cloud == raw
            assert rec.is_mock is True
            assert (rec.num_points or 0) > 0
        finally:
            manager.close_all()
