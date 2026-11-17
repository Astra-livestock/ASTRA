"""
Модели камер (изоляция хозяйств в clean(), защита путей, подписи), задача
асинхронной реконструкции, менеджер камер, mock-камера и базовый
синхронный снимок.
"""
import threading
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest
from django.core.exceptions import ValidationError

from apps.accounts.tests.factories import TenantFactory
from apps.cameras import tasks
from apps.cameras.adapters import manager as manager_mod
from apps.cameras.adapters.base import BaseCameraAdapter, CameraBusyError, CameraError, Frame
from apps.cameras.adapters.manager import CameraManager, list_all_devices
from apps.cameras.adapters.mock import MockCameraAdapter
from apps.cameras.models import (
    Capture,
    MultiCameraSession,
    MultiCameraSessionDevice,
    RecordingSession,
)
from apps.cameras.permissions import CameraAdminPermission
from apps.cameras.tests.factories import (
    CameraDeviceFactory,
    CameraSessionFactory,
    CaptureFactory,
    MultiCameraSessionFactory,
    PointCloudFactory,
    RecordingSessionFactory,
)
from apps.core.tests.factories import AnimalFactory, LocationFactory, SpeciesFactory


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")


@pytest.mark.django_db
class TestModelsClean:
    def test_str(self):
        session = CameraSessionFactory(name="")
        multi = MultiCameraSessionFactory(name="")
        rec = RecordingSessionFactory()
        link = MultiCameraSessionDevice.objects.create(tenant=multi.tenant, multi_session=multi,
                                                       camera=CameraDeviceFactory(tenant=multi.tenant))
        for obj, part in ((session.camera, session.camera.name), (session, "session-"),
                          (CaptureFactory(session=session), ""), (PointCloudFactory(session=session), "Облако точек"),
                          (multi, "multi-session-"), (rec, "Запись ("), (link, str(multi.id))):
            assert part in str(obj)

    def test_camera_session_species_and_foreign_location(self):
        session = CameraSessionFactory(species=SpeciesFactory())
        session.clean()
        session.location = LocationFactory()
        with pytest.raises(ValidationError):
            session.clean()

    def test_capture_foreign_objects(self):
        cap = CaptureFactory()
        other = TenantFactory()
        for field, value in (("session", CameraSessionFactory()), ("camera", CameraDeviceFactory(tenant=other)),
                             ("animal", AnimalFactory(tenant=other))):
            fresh = Capture.objects.get(pk=cap.pk)
            setattr(fresh, field, value)
            with pytest.raises(ValidationError):
                fresh.clean()

    def test_point_cloud_clean(self):
        pc = PointCloudFactory(file_path="captures/a.ply")
        pc.clean()
        pc.file_path = "../etc/passwd"
        with pytest.raises(ValidationError):
            pc.clean()
        pc.file_path = "x.ply"
        pc.animal = AnimalFactory()
        with pytest.raises(ValidationError):
            pc.clean()

    def test_multi_session_clean(self):
        multi = MultiCameraSessionFactory(species=SpeciesFactory())
        multi.clean()
        multi.location = LocationFactory()
        with pytest.raises(ValidationError):
            multi.clean()

    def test_recording_clean(self):
        rec = RecordingSessionFactory()
        rec.clean()
        for field, value in (("camera_session", CameraSessionFactory()),
                             ("multi_session", MultiCameraSessionFactory())):
            fresh = RecordingSession.objects.get(pk=rec.pk)
            setattr(fresh, field, value)
            with pytest.raises(ValidationError):
                fresh.clean()
        fresh = RecordingSession.objects.get(pk=rec.pk)
        fresh.rgb_file_path = "/abs/rgb.mp4"
        with pytest.raises(ValidationError):
            fresh.clean()

    def test_multi_device_clean(self):
        multi = MultiCameraSessionFactory()
        link = MultiCameraSessionDevice(tenant=multi.tenant, multi_session=multi,
                                        camera=CameraDeviceFactory(tenant=multi.tenant))
        link.clean()
        link.camera = CameraDeviceFactory()
        with pytest.raises(ValidationError):
            link.clean()
        link.multi_session = MultiCameraSessionFactory()
        with pytest.raises(ValidationError):
            link.clean()
        assert MultiCameraSession.Status.RUNNING


@pytest.mark.django_db
class TestReconstructTask:
    def test_missing_and_success(self):
        assert tasks.reconstruct_point_cloud_async("00000000-0000-0000-0000-000000000000") is None
        raw = PointCloudFactory()
        fake = SimpleNamespace(id="rec-1")
        with mock.patch("apps.cameras.services.reconstruct_point_cloud", return_value=fake) as rec:
            assert tasks.reconstruct_point_cloud_async(str(raw.id), voxel_size_m=0.05) == "rec-1"
        assert rec.call_args.kwargs["voxel_size_m"] == 0.05


class Broken(BaseCameraAdapter):
    KIND = "broken"

    @classmethod
    def is_sdk_available(cls):
        raise RuntimeError("import crash")

    @classmethod
    def list_devices(cls):
        return []

    def open_camera(self):
        pass

    def close_camera(self):
        pass

    def capture_rgb(self):
        return Frame()


class Flaky(Broken):
    KIND = "flaky"

    @classmethod
    def is_sdk_available(cls):
        return True

    @classmethod
    def list_devices(cls):
        raise RuntimeError("usb enumeration failed")


class TestManager:
    def test_discovery_errors(self):
        with mock.patch.object(manager_mod, "DISCOVERY_ADAPTERS", [Broken, Flaky]):
            found = list_all_devices(include_mock=False)
        assert found[0]["sdk_available"] is False and "usb enumeration" in found[1]["error"]

    def test_close_unknown_lock_errors_and_busy(self):
        mgr = CameraManager()
        mgr.close("mock", "nope")
        with pytest.raises(CameraError):
            mgr.get_lock("mock", "nope")
        mgr.open("mock", "busy-1")
        lock = mgr.get_lock("mock", "busy-1")
        taken, release = threading.Event(), threading.Event()

        def hold():
            with lock:
                taken.set()
                release.wait(5)

        holder = threading.Thread(target=hold)
        holder.start()
        taken.wait(5)
        try:
            with pytest.raises(CameraBusyError), mgr.acquire("mock", "busy-1", timeout=0.01):
                pass
        finally:
            release.set()
            holder.join(5)
        mgr.close_all()


class TestMockAndBase:
    def test_mock_opens_lazily(self):
        for method in ("capture_point_map", "capture_point_cloud_raw", "capture_synchronized"):
            cam = MockCameraAdapter()
            assert getattr(cam, method)() is not None and cam.is_open()

    def test_base_synchronized_with_depth_and_cloud(self):
        class Full(Broken):
            @classmethod
            def is_sdk_available(cls):
                return True

            def capture_depth(self):
                return Frame(depth=np.ones((2, 2)), metadata={"d": 1})

            def capture_point_cloud_raw(self):
                return Frame(point_cloud=np.zeros((1, 3)), colors=np.zeros((1, 3)), metadata={"pc": 1})

        cam = Full()
        cam._is_open = True
        frame = cam.capture_synchronized()
        assert frame.depth is not None and frame.point_cloud is not None and frame.metadata == {"d": 1, "pc": 1}


@pytest.mark.django_db
def test_admin_permission_object_check(rf):
    camera = CameraDeviceFactory()
    request = rf.get("/")
    request.user = SimpleNamespace(tenant_id=camera.tenant_id, tenant=camera.tenant)
    request.tenant = camera.tenant
    assert CameraAdminPermission().has_object_permission(request, None, camera)
