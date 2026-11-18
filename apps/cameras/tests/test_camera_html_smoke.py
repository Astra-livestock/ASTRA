"""
HTML smoke tests — структурные регрессии шаблонов cameras/.

Ловим:
  * Забыли подключить кнопку/виджет/скрипт.
  * Сломали Django auto-escape (XSS в имени камеры протёк бы).
  * Пропустили подключение base.html.

Проверяем ID/классы/имена скриптов, НЕ текст — он часто меняется.
"""
from __future__ import annotations

import pytest
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.cameras.models import CameraDevice
from apps.cameras.tests.factories import (
    CameraDeviceFactory,
    CameraSessionFactory,
    RecordingSessionFactory,
)

pytestmark = pytest.mark.smoke


def _login(client: Client, user):
    user.set_password("testpass1234")
    user.save()
    assert client.login(email=user.email, password="testpass1234")


@pytest.mark.django_db
class TestCamerasListHtml:
    def test_list_page_renders_for_admin(self):
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK, name="Cam-Alpha")
        user = UserFactory(tenant=cam.tenant, role="admin")
        client = Client()
        _login(client, user)

        resp = client.get("/cameras/")
        assert resp.status_code == 200
        body = resp.content.decode("utf-8")
        # Заголовок страницы — h1 (размер задаёт класс h4)
        assert '<h1 class="h4' in body
        # Таблица камер
        assert "<table" in body
        # Камера видна в списке
        assert "Cam-Alpha" in body

    def test_list_page_has_action_buttons(self):
        """3 кнопки действий: healthcheck / capture / preview."""
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        user = UserFactory(tenant=cam.tenant, role="admin")
        client = Client()
        _login(client, user)

        resp = client.get("/cameras/")
        assert resp.status_code == 200
        body = resp.content.decode("utf-8")
        # Эвристика: 3 кнопки в action-cell содержат icons
        assert "bi-activity" in body, "missing healthcheck button icon"
        assert "bi-play-fill" in body, "missing open-stream button icon"
        assert "bi-eye" in body, "missing preview button icon"

    def test_list_unauthorized_redirects_to_login(self):
        client = Client()
        resp = client.get("/cameras/")
        # LoginRequiredMixin → 302
        assert resp.status_code in (302, 401, 403)

    def test_camera_name_xss_escaped(self):
        """Имя камеры с <script> должно быть escaped в HTML."""
        attacker_name = '<script>alert("xss")</script>Camera'
        cam = CameraDeviceFactory(
            kind=CameraDevice.Kind.MOCK, name=attacker_name,
        )
        user = UserFactory(tenant=cam.tenant, role="admin")
        client = Client()
        _login(client, user)

        resp = client.get("/cameras/")
        assert resp.status_code == 200
        body = resp.content.decode("utf-8")
        # Должно быть escaped — НЕ literally <script>
        assert "<script>alert(" not in body
        assert "&lt;script&gt;" in body or "&lt;script>" in body


@pytest.mark.django_db
class TestRecordingsListHtml:
    def test_recordings_page_renders(self):
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        sess = CameraSessionFactory(camera=cam, tenant=cam.tenant)
        RecordingSessionFactory(
            camera=cam, tenant=cam.tenant, camera_session=sess,
        )
        user = UserFactory(tenant=cam.tenant, role="admin")
        client = Client()
        _login(client, user)

        resp = client.get("/cameras/recordings/")
        assert resp.status_code == 200
        body = resp.content.decode("utf-8")
        assert "<table" in body or "card" in body, "recordings page has no list container"

    def test_recordings_only_shows_own_tenant(self):
        """Recording'и другого tenant не должны быть видны admin'у первого tenant."""
        cam_a = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        cam_b = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        RecordingSessionFactory(camera=cam_a, tenant=cam_a.tenant)
        rec_b = RecordingSessionFactory(camera=cam_b, tenant=cam_b.tenant)
        user_a = UserFactory(tenant=cam_a.tenant, role="admin")
        client = Client()
        _login(client, user_a)

        resp = client.get("/cameras/recordings/")
        assert resp.status_code == 200
        body = resp.content.decode("utf-8")
        # storage_prefix / id чужого tenant'а не должен появляться
        assert str(rec_b.id) not in body, "tenant-isolation leak on recordings page"


@pytest.mark.django_db
class TestPointCloudsHtml:
    def test_point_clouds_page_renders(self):
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        user = UserFactory(tenant=cam.tenant, role="admin")
        client = Client()
        _login(client, user)

        resp = client.get("/cameras/point-clouds/")
        assert resp.status_code == 200


@pytest.mark.django_db
class TestMultiCameraHtml:
    def test_multi_camera_page_renders(self):
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        user = UserFactory(tenant=cam.tenant, role="admin")
        client = Client()
        _login(client, user)

        resp = client.get("/cameras/multi/")
        assert resp.status_code == 200


@pytest.mark.django_db
class TestModelsRegistryHtml:
    def test_models_page_renders(self):
        cam = CameraDeviceFactory(kind=CameraDevice.Kind.MOCK)
        user = UserFactory(tenant=cam.tenant, role="admin")
        client = Client()
        _login(client, user)

        resp = client.get("/cameras/models/")
        assert resp.status_code == 200
