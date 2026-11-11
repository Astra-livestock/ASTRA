"""Тесты моделей apps.cameras: tenant isolation, immutability, валидация."""
from datetime import UTC, datetime

import pytest
from django.core.exceptions import ValidationError

from apps.accounts.tests.factories import TenantFactory
from apps.cameras.models import CameraDevice, CameraSession, Capture, PointCloud
from apps.cameras.tests.factories import (
    CameraDeviceFactory,
    CameraSessionFactory,
    CaptureFactory,
    PointCloudFactory,
)
from apps.core.tests.factories import AnimalFactory, SpeciesFactory

pytestmark = pytest.mark.django_db


class TestCameraDevice:
    def test_create(self):
        t = TenantFactory()
        cam = CameraDeviceFactory(tenant=t, name="ZED-1", kind=CameraDevice.Kind.ZED_2I)
        assert cam.pk
        assert cam.tenant == t
        assert cam.status == CameraDevice.Status.UNKNOWN

    def test_unique_serial_per_tenant(self):
        t = TenantFactory()
        CameraDeviceFactory(tenant=t, serial_number="SN-1")
        with pytest.raises(Exception):
            CameraDeviceFactory(tenant=t, serial_number="SN-1")

    def test_empty_serial_no_unique_constraint(self):
        """Камеры с пустым серийником не конфликтуют."""
        t = TenantFactory()
        CameraDeviceFactory(tenant=t, serial_number="")
        CameraDeviceFactory(tenant=t, serial_number="")  # должно пройти


class TestCameraSession:
    def test_storage_prefix_generated(self):
        t = TenantFactory()
        sp = SpeciesFactory()
        cam = CameraDeviceFactory(tenant=t)
        s = CameraSessionFactory(tenant=t, camera=cam, species=sp)
        assert s.storage_prefix.startswith(f"captures/{sp.code}/unknown/")
        assert str(s.id) in s.storage_prefix

    def test_storage_prefix_with_animal(self):
        t = TenantFactory()
        sp = SpeciesFactory()
        animal = AnimalFactory(tenant=t, species=sp)
        cam = CameraDeviceFactory(tenant=t)
        s = CameraSessionFactory(tenant=t, camera=cam, species=sp, animal=animal)
        assert f"captures/{sp.code}/{animal.id}/{s.id}" == s.storage_prefix

    def test_tenant_isolation_camera(self):
        t1 = TenantFactory()
        t2 = TenantFactory()
        cam_in_t1 = CameraDeviceFactory(tenant=t1)
        s = CameraSession(tenant=t2, camera=cam_in_t1, mode="manual")
        with pytest.raises(ValidationError):
            s.clean()

    def test_tenant_isolation_animal(self):
        t1 = TenantFactory()
        t2 = TenantFactory()
        animal_in_t1 = AnimalFactory(tenant=t1)
        cam = CameraDeviceFactory(tenant=t2)
        sp = animal_in_t1.species
        s = CameraSession(tenant=t2, camera=cam, species=sp, animal=animal_in_t1, mode="manual")
        with pytest.raises(ValidationError):
            s.clean()


class TestCapture:
    def _setup(self):
        t = TenantFactory()
        sp = SpeciesFactory()
        cam = CameraDeviceFactory(tenant=t)
        s = CameraSessionFactory(tenant=t, camera=cam, species=sp)
        return t, sp, cam, s

    def test_create(self):
        t, sp, cam, s = self._setup()
        cap = CaptureFactory(
            tenant=t, session=s, camera=cam,
            kind=Capture.Kind.RGB,
            file_path="captures/sheep/unknown/" + str(s.id) + "/rgb/test.png",
        )
        assert cap.pk

    def test_immutable_file_path(self):
        t, sp, cam, s = self._setup()
        cap = CaptureFactory(tenant=t, session=s, camera=cam)
        cap.file_path = "captures/other/path.png"
        with pytest.raises(ValueError, match="file_path"):
            cap.save()

    def test_cannot_delete(self):
        t, sp, cam, s = self._setup()
        cap = CaptureFactory(tenant=t, session=s, camera=cam)
        with pytest.raises(ValueError):
            cap.delete()

    def test_path_traversal_rejected(self):
        t, sp, cam, s = self._setup()
        cap = Capture(
            tenant=t, session=s, camera=cam,
            kind=Capture.Kind.RGB,
            file_path="../../etc/passwd",
            captured_at=datetime.now(UTC),
        )
        with pytest.raises(ValidationError):
            cap.clean()

    def test_absolute_path_rejected(self):
        t, sp, cam, s = self._setup()
        cap = Capture(
            tenant=t, session=s, camera=cam,
            kind=Capture.Kind.RGB,
            file_path="/etc/passwd",
            captured_at=datetime.now(UTC),
        )
        with pytest.raises(ValidationError):
            cap.clean()


class TestPointCloud:
    def _setup(self):
        t = TenantFactory()
        sp = SpeciesFactory()
        cam = CameraDeviceFactory(tenant=t)
        s = CameraSessionFactory(tenant=t, camera=cam, species=sp)
        return t, sp, cam, s

    def test_create(self):
        t, sp, cam, s = self._setup()
        pc = PointCloudFactory(
            tenant=t, session=s, camera=cam,
            kind=PointCloud.Kind.RAW,
            file_path=f"captures/sheep/unknown/{s.id}/point_cloud_raw/test.ply",
        )
        assert pc.pk
        assert pc.kind == PointCloud.Kind.RAW

    def test_immutable(self):
        t, sp, cam, s = self._setup()
        pc = PointCloudFactory(tenant=t, session=s, camera=cam)
        pc.file_path = "other.ply"
        with pytest.raises(ValueError):
            pc.save()

    def test_cannot_delete(self):
        t, sp, cam, s = self._setup()
        pc = PointCloudFactory(tenant=t, session=s, camera=cam)
        with pytest.raises(ValueError):
            pc.delete()
