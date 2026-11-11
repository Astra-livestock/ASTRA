"""Factory-boy фабрики для apps.cameras."""
from datetime import UTC, datetime

import factory

from apps.accounts.tests.factories import TenantFactory
from apps.cameras.models import (
    CameraDevice,
    CameraSession,
    Capture,
    MultiCameraSession,
    PointCloud,
    RecordingSession,
)


class CameraDeviceFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = CameraDevice

    tenant = factory.SubFactory(TenantFactory)
    name = factory.Sequence(lambda n: f"Camera #{n}")
    kind = CameraDevice.Kind.MOCK
    serial_number = factory.Sequence(lambda n: f"mock-{n:04d}")
    supports_rgb = True
    supports_depth = True
    supports_point_cloud = True


class CameraSessionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = CameraSession

    tenant = factory.LazyAttribute(lambda o: o.camera.tenant)
    camera = factory.SubFactory(CameraDeviceFactory)
    name = factory.Sequence(lambda n: f"Session #{n}")
    mode = CameraSession.Mode.MANUAL
    status = CameraSession.Status.RUNNING


class CaptureFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Capture

    tenant = factory.LazyAttribute(lambda o: o.session.tenant)
    session = factory.SubFactory(CameraSessionFactory)
    camera = factory.LazyAttribute(lambda o: o.session.camera)
    kind = Capture.Kind.RGB
    file_path = factory.Sequence(lambda n: f"captures/test/{n}.png")
    file_format = "png"
    mime_type = "image/png"
    captured_at = factory.LazyFunction(lambda: datetime.now(UTC))


class PointCloudFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = PointCloud

    tenant = factory.LazyAttribute(lambda o: o.session.tenant)
    session = factory.SubFactory(CameraSessionFactory)
    camera = factory.LazyAttribute(lambda o: o.session.camera)
    kind = PointCloud.Kind.RAW
    file_format = PointCloud.Format.PLY
    file_path = factory.Sequence(lambda n: f"captures/test/{n}.ply")
    captured_at = factory.LazyFunction(lambda: datetime.now(UTC))


class RecordingSessionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = RecordingSession

    tenant = factory.SubFactory(TenantFactory)
    camera = factory.LazyAttribute(
        lambda o: CameraDeviceFactory(tenant=o.tenant)
    )
    kind = RecordingSession.Kind.RGB_VIDEO
    fps_target = 15
    status = RecordingSession.Status.PENDING


class MultiCameraSessionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = MultiCameraSession

    tenant = factory.SubFactory(TenantFactory)
    name = factory.Sequence(lambda n: f"Multi #{n}")
    mode = MultiCameraSession.Mode.MANUAL
    sync_mode = MultiCameraSession.SyncMode.SOFTWARE
    status = MultiCameraSession.Status.PREPARING
