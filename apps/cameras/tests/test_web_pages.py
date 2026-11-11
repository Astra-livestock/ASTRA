"""Smoke + tenant-isolation тесты web-страниц apps.cameras.

Камеры доступны любому аутентифицированному пользователю своего хозяйства
(LoginRequiredMixin + tenant-scoping в querysetах). Детальные страницы и раздача
файлов изолированы по tenant через _check_tenant_or_403.
"""
from __future__ import annotations

import uuid

import pytest

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras.tests.factories import (
    CameraSessionFactory,
    CaptureFactory,
    RecordingSessionFactory,
)

pytestmark = pytest.mark.django_db

# Страницы без параметров — должны открываться для авторизованного пользователя с tenant.
SIMPLE_PAGES = [
    "/cameras/",
    "/cameras/capture/",
    "/cameras/multi/",
    "/cameras/recordings/",
    "/cameras/models/",
    "/cameras/point-clouds/",
]


@pytest.mark.parametrize("url", SIMPLE_PAGES)
def test_pages_render_for_authenticated_tenant_user(client, url):
    t = TenantFactory()
    u = UserFactory(tenant=t, role="zootech")
    client.force_login(u)
    r = client.get(url)
    assert r.status_code == 200, f"{url} → {r.status_code}"


@pytest.mark.parametrize("url", SIMPLE_PAGES)
def test_pages_require_login(client, url):
    """Аноним перенаправляется на логин (или 403) — не видит данные камер."""
    r = client.get(url)
    assert r.status_code in (302, 403), f"{url} доступна анониму: {r.status_code}"


class TestTenantIsolation:
    def _login(self, client, tenant, role="admin"):
        u = UserFactory(tenant=tenant, role=role)
        client.force_login(u)
        return u

    def test_session_detail_same_tenant_ok(self, client):
        t = TenantFactory()
        self._login(client, t)
        sess = CameraSessionFactory(camera__tenant=t)
        r = client.get(f"/cameras/sessions/{sess.id}/")
        assert r.status_code == 200

    def test_session_detail_cross_tenant_forbidden(self, client):
        t1, t2 = TenantFactory(), TenantFactory()
        self._login(client, t1)
        sess = CameraSessionFactory(camera__tenant=t2)
        r = client.get(f"/cameras/sessions/{sess.id}/")
        assert r.status_code == 403

    def test_session_detail_missing_404(self, client):
        t = TenantFactory()
        self._login(client, t)
        r = client.get(f"/cameras/sessions/{uuid.uuid4()}/")
        assert r.status_code == 404

    def test_recording_detail_cross_tenant_forbidden(self, client):
        t1, t2 = TenantFactory(), TenantFactory()
        self._login(client, t1)
        rec = RecordingSessionFactory(tenant=t2)
        r = client.get(f"/cameras/recordings/{rec.id}/")
        assert r.status_code == 403

    def test_capture_file_cross_tenant_forbidden(self, client):
        """Чужой файл-снимок не отдаётся (403 ещё до чтения с диска)."""
        t1, t2 = TenantFactory(), TenantFactory()
        self._login(client, t1)
        cap = CaptureFactory(session__camera__tenant=t2)
        r = client.get(f"/cameras/captures/{cap.id}/file/")
        assert r.status_code == 403

    def test_capture_file_same_tenant_missing_file_404(self, client):
        """Свой снимок, но файла нет на диске → 404 (не 500)."""
        t = TenantFactory()
        self._login(client, t)
        cap = CaptureFactory(session__camera__tenant=t)
        r = client.get(f"/cameras/captures/{cap.id}/file/")
        assert r.status_code == 404
