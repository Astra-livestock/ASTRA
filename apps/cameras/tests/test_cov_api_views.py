"""
API камер: фильтры списков, состояние камеры, запуск сессии с животным и
местом, ошибки SDK при снимках, записи и мультикамерные сессии (сервисы
записи подменены), ручка discovery от агента.
"""
import uuid
from types import SimpleNamespace
from unittest import mock

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras import services
from apps.cameras import views as cam_views
from apps.cameras.adapters import SdkUnavailableError
from apps.cameras.models import CameraSession, PointCloud
from apps.cameras.tests.factories import (
    CameraDeviceFactory,
    CameraSessionFactory,
    CaptureFactory,
    MultiCameraSessionFactory,
    PointCloudFactory,
    RecordingSessionFactory,
)
from apps.core.tests.factories import AnimalFactory, LocationFactory, SpeciesFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")


@pytest.fixture
def env():
    tenant = TenantFactory()
    api = APIClient()
    user = UserFactory(tenant=tenant, role="admin")
    api.force_authenticate(user)
    camera = CameraDeviceFactory(tenant=tenant)
    session = CameraSessionFactory(camera=camera)
    return SimpleNamespace(tenant=tenant, api=api, user=user, camera=camera, session=session)


def rows(resp):
    data = resp.json()
    return data["results"] if isinstance(data, dict) and "results" in data else data


class TestListsAndHealth:
    def test_filters(self, env):
        api, cam, sess = env.api, env.camera, env.session
        animal = AnimalFactory(tenant=env.tenant)
        cap = CaptureFactory(session=sess, animal=animal)
        PointCloudFactory(session=sess)
        RecordingSessionFactory(tenant=env.tenant, camera=cam)
        MultiCameraSessionFactory(tenant=env.tenant)
        cases = [
            ("camera-sessions", {"camera": cam.id, "animal": animal.id, "mode": "manual", "status": "running"}, 0),
            ("camera-sessions", {"camera": cam.id, "mode": "manual"}, 1),
            ("captures", {"session": sess.id, "kind": "rgb", "animal": animal.id}, 1),
            ("point-clouds", {"session": sess.id, "kind": "raw"}, 1),
            ("recordings", {"camera": cam.id, "status": "pending", "kind": "rgb_video"}, 1),
            ("multi-camera-sessions", {"status": "preparing", "mode": "manual"}, 1),
        ]
        for path, params, expected in cases:
            assert len(rows(api.get(f"/api/{path}/", params))) == expected, path
        assert cap.animal == animal
        health = api.get(f"/api/cameras/{cam.id}/health/").json()
        assert health["id"] == str(cam.id)

    def test_create_session_directly(self, env):
        resp = env.api.post("/api/camera-sessions/", {"camera": str(env.camera.id), "name": "direct"},
                            format="json")
        assert resp.status_code == 201, resp.content
        assert CameraSession.objects.get(pk=resp.json()["id"]).operator == env.user


class TestSessionStartAndCaptures:
    def test_start_with_animal_location_species(self, env):
        animal = AnimalFactory(tenant=env.tenant)
        location = LocationFactory(tenant=env.tenant)
        resp = env.api.post("/api/camera-sessions/start/", {
            "camera_id": str(env.camera.id), "species_id": str(SpeciesFactory().id),
            "animal_id": str(animal.id), "location_id": str(location.id)}, format="json")
        assert resp.status_code == 201, resp.content
        session = CameraSession.objects.get(pk=resp.json()["id"])
        assert (session.animal, session.location) == (animal, location)

    @pytest.mark.parametrize("action,service", [
        ("capture-rgb", "capture_rgb_for_session"),
        ("capture-depth", "capture_depth_for_session"),
        ("capture-point-map", "capture_point_map_for_session"),
        ("capture-point-cloud-raw", "capture_raw_point_cloud_for_session"),
    ])
    def test_sdk_unavailable(self, env, action, service):
        url = f"/api/camera-sessions/{env.session.id}/{action}/"
        with mock.patch.object(services, service, side_effect=SdkUnavailableError("no sdk")):
            assert env.api.post(url).status_code == 503
        if action != "capture-rgb":
            with mock.patch.object(services, service, side_effect=RuntimeError("bad frame")):
                assert env.api.post(url).status_code == 400

    def test_point_map_success(self, env):
        resp = env.api.post(f"/api/camera-sessions/{env.session.id}/capture-point-map/")
        assert resp.status_code == 201, resp.content

    def test_reconstruct_requires_raw(self, env):
        cloud = PointCloudFactory(session=env.session, kind=PointCloud.Kind.FILTERED)
        assert env.api.post(f"/api/point-clouds/{cloud.id}/reconstruct/").status_code == 400


class TestRecordings:
    def test_start_recording_errors_and_list(self, env):
        url = f"/api/camera-sessions/{env.session.id}/start-recording/"
        assert env.api.post(url, {"camera_id": str(uuid.uuid4())}, format="json").status_code == 400
        target = "apps.cameras.recording_services.start_recording_session"
        with mock.patch(target, side_effect=SdkUnavailableError("no sdk")):
            assert env.api.post(url, {}, format="json").status_code == 503
        with mock.patch(target, side_effect=ValueError("busy")):
            assert env.api.post(url, {}, format="json").status_code == 400
        rec = RecordingSessionFactory(tenant=env.tenant, camera=env.camera, camera_session=env.session)
        assert [r["id"] for r in env.api.get(f"/api/camera-sessions/{env.session.id}/recordings/").json()] == [
            str(rec.id)]

    def test_cancel_recording(self, env):
        rec = RecordingSessionFactory(tenant=env.tenant, camera=env.camera)
        with mock.patch.object(cam_views.recording_services, "cancel_recording_session", return_value=rec) as cancel:
            assert env.api.post(f"/api/recordings/{rec.id}/cancel/").status_code == 200
        cancel.assert_called_once()


class TestMultiCamera:
    def test_start_validation_and_success(self, env):
        url = "/api/multi-camera-sessions/start/"
        other = CameraDeviceFactory()
        assert env.api.post(url, {"cameras": [str(other.id)]}, format="json").status_code == 400
        multi = MultiCameraSessionFactory(tenant=env.tenant)
        body = {"cameras": [str(env.camera.id)], "species_id": str(SpeciesFactory().id),
                "location_id": str(LocationFactory(tenant=env.tenant).id)}
        target = "apps.cameras.recording_services.start_multi_camera_session"
        with mock.patch(target, return_value=multi) as start:
            assert env.api.post(url, body, format="json").status_code == 201
        assert start.call_args.kwargs["location"] is not None
        with mock.patch(target, side_effect=ValueError("one camera only")):
            assert env.api.post(url, body, format="json").status_code == 400

    def test_stop(self, env):
        multi = MultiCameraSessionFactory(tenant=env.tenant)
        with mock.patch("apps.cameras.recording_services.stop_multi_camera_session", return_value=multi):
            assert env.api.post(f"/api/multi-camera-sessions/{multi.id}/stop/").status_code == 200


class TestAgentDiscovery:
    def test_payloads(self, settings):
        settings.CAMERA_AGENT_TOKEN = "tok"
        api = APIClient()
        url = "/api/agent/discovery/"
        assert api.post(url, {"devices": []}, format="json").status_code in (401, 403)
        api.credentials(HTTP_X_AGENT_TOKEN="tok")
        assert api.post(url, {"agent_id": "a1", "devices": "nope"}, format="json").status_code == 400
        assert api.post(url, {"agent_id": "a1", "devices": [{}, {}]}, format="json").json() == {
            "ok": True, "agent_id": "a1", "count": 2}
