"""
Сервисы камер: пульс агента, изоляция хозяйств при старте сессии, кодирование
кадров всех видов, облака точек NPY/XYZ и реконструкция (NumPy и open3d).
"""
import sys
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras import services, storage
from apps.cameras.adapters import NotSupportedError
from apps.cameras.adapters.base import Frame
from apps.cameras.models import CameraDevice, CameraSession, Capture, PointCloud
from apps.cameras.tests.factories import CameraDeviceFactory, CameraSessionFactory
from apps.core.tests.factories import AnimalFactory, LocationFactory

pytestmark = pytest.mark.django_db
RGB = np.zeros((4, 4, 3), dtype=np.uint8)


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")


@pytest.fixture
def session():
    return CameraSessionFactory()


def cloud_points(n=60, outliers=True, seed=1):
    rng = np.random.default_rng(seed)
    pts = rng.normal(0, 0.01, size=(n, 3)).astype(np.float32) + 1.0
    if outliers:
        pts[-1] = [50, 50, 50]
    return pts


class TestAgentStatus:
    def test_unknown_status_and_extra(self):
        device = CameraDeviceFactory(config_json={"fps": 5})
        services.sync_camera_status_from_agent(device=device, status="exploded", extra={"temp": 61})
        device.refresh_from_db()
        assert device.status == CameraDevice.Status.UNKNOWN
        assert device.config_json == {"fps": 5, "agent_extra": {"temp": 61}}


class TestSessions:
    def test_foreign_animal_and_location(self):
        tenant = TenantFactory()
        camera = CameraDeviceFactory(tenant=tenant)
        user = UserFactory(tenant=tenant)
        with pytest.raises(ValueError):
            services.start_session(tenant=tenant, camera=camera, operator=user, animal=AnimalFactory())
        with pytest.raises(ValueError):
            services.start_session(tenant=tenant, camera=camera, operator=user, location=LocationFactory())

    def test_finish_validation_and_metadata_error(self, session):
        with pytest.raises(ValueError):
            services.finish_session(session, status="paused")
        with mock.patch.object(storage, "write_session_metadata", side_effect=OSError("disk")):
            services.finish_session(session)
        assert session.status == CameraSession.Status.COMPLETED

    def test_closed_session_rejects_captures(self, session):
        CameraSession.objects.filter(pk=session.pk).update(status=CameraSession.Status.COMPLETED)
        session.refresh_from_db()
        with pytest.raises(ValueError):
            services.record_capture(session=session, kind=Capture.Kind.RGB, frame=Frame(rgb=RGB))
        with pytest.raises(ValueError):
            services.record_point_cloud(session=session, frame=Frame(point_cloud=cloud_points()))


class TestEncoding:
    @pytest.mark.parametrize("kind,mime", [(Capture.Kind.IR, "image/png"), (Capture.Kind.PREVIEW, "image/jpeg")])
    def test_ir_and_preview(self, kind, mime):
        data, got = services._encode_frame_for_kind(Frame(rgb=RGB), kind)
        assert got == mime and data
        gray = Frame(rgb=np.zeros((4, 4), dtype=np.uint8))
        assert services._encode_frame_for_kind(gray, Capture.Kind.PREVIEW)[1] == "image/jpeg"

    @pytest.mark.parametrize("kind", [Capture.Kind.RGB, Capture.Kind.DEPTH, Capture.Kind.POINT_MAP,
                                      Capture.Kind.IR, Capture.Kind.PREVIEW])
    def test_missing_data(self, kind):
        with pytest.raises(ValueError):
            services._encode_frame_for_kind(Frame(), kind)

    def test_unsupported_kind(self):
        with pytest.raises(NotSupportedError):
            services._encode_frame_for_kind(Frame(rgb=RGB), Capture.Kind.MASK)


class TestPointClouds:
    def test_formats(self, session):
        for fmt in (PointCloud.Format.NPY, PointCloud.Format.XYZ):
            pc = services.record_point_cloud(session=session, frame=Frame(point_cloud=cloud_points(5)),
                                             file_format=fmt)
            assert pc.file_format == fmt
        with pytest.raises(NotSupportedError):
            services.record_point_cloud(session=session, frame=Frame(point_cloud=cloud_points(5)),
                                        file_format=PointCloud.Format.PCD)
        with pytest.raises(ValueError):
            services.record_point_cloud(session=session, frame=Frame())

    def test_reconstruct_numpy_with_colors_drops_outliers(self, session):
        pts = cloud_points()
        colors = np.full((len(pts), 3), 200, dtype=np.uint8)
        raw = services.record_point_cloud(session=session, frame=Frame(point_cloud=pts, colors=colors))
        with mock.patch.dict(sys.modules, {"open3d": None}):
            rec = services.reconstruct_point_cloud(raw_cloud=raw, voxel_size_m=0.001, statistical_nb=5)
        assert rec.metadata_json["backend"] == "numpy"
        assert rec.num_points < len(pts)  # выброс удалён
        xyz, cols, _ = storage.decode_ply_ascii(storage.read_bytes(rec.file_path))
        assert len(xyz) == len(cols) == rec.num_points

    def test_reconstruct_npy_and_errors(self, session):
        raw = services.record_point_cloud(session=session, frame=Frame(point_cloud=cloud_points(3)),
                                          file_format=PointCloud.Format.NPY)
        with mock.patch.dict(sys.modules, {"open3d": None}):
            assert services.reconstruct_point_cloud(raw_cloud=raw).num_points >= 1
        rec = PointCloud.objects.get(parent_cloud=raw)
        with pytest.raises(ValueError):
            services.reconstruct_point_cloud(raw_cloud=rec)
        xyz = services.record_point_cloud(session=session, frame=Frame(point_cloud=cloud_points(3)),
                                          file_format=PointCloud.Format.XYZ)
        with pytest.raises(NotSupportedError):
            services.reconstruct_point_cloud(raw_cloud=xyz)
        empty = services.record_point_cloud(session=session, frame=Frame(point_cloud=np.zeros((0, 3))),
                                            file_format=PointCloud.Format.NPY)
        with pytest.raises(ValueError):
            services.reconstruct_point_cloud(raw_cloud=empty)

    def test_reconstruct_with_open3d(self, session):
        pts = cloud_points(10, outliers=False)
        colors = np.full((10, 3), 255, dtype=np.uint8)
        raw = services.record_point_cloud(session=session, frame=Frame(point_cloud=pts, colors=colors))

        class Pcd:
            points = colors_ = None

            def voxel_down_sample(self, voxel_size):
                return self

            def remove_statistical_outlier(self, nb_neighbors, std_ratio):
                return self, None

            def has_colors(self):
                return self.colors is not None

        o3d = SimpleNamespace(geometry=SimpleNamespace(PointCloud=Pcd),
                              utility=SimpleNamespace(Vector3dVector=np.asarray))
        with mock.patch.dict(sys.modules, {"open3d": o3d}):
            rec = services.reconstruct_point_cloud(raw_cloud=raw)
        assert rec.metadata_json["backend"] == "open3d" and rec.num_points == 10

    def test_numpy_helpers_edge_cases(self):
        pts = cloud_points(3)
        assert services._voxel_downsample_numpy(pts, 0.0).shape == (3, 3)
        assert services._statistical_inlier_mask(pts, 5, 2.0).all()
        with mock.patch.dict(sys.modules, {"scipy.spatial": None}):
            assert services._statistical_inlier_mask(cloud_points(20), 5, 2.0).all()
