"""
HTML smoke для apps/iot — защита от регрессии Bug #4 (template missing → 500).

Если templates/iot/device_list.html будет удалён или переименован — этот
тест поймает 500 раньше пользователя.
"""
from __future__ import annotations

import pytest
from django.test import Client

from apps.accounts.tests.factories import UserFactory

pytestmark = pytest.mark.smoke


def _login_admin():
    u = UserFactory(role="admin")
    u.set_password("testpass1234")
    u.save()
    c = Client()
    assert c.login(email=u.email, password="testpass1234")
    return c, u


@pytest.mark.django_db
class TestIoTHTMLSmoke:
    def test_device_list_renders(self):
        c, _ = _login_admin()
        resp = c.get("/iot/devices/")
        assert resp.status_code == 200, (
            f"/iot/devices/ должен рендериться (template templates/iot/device_list.html). "
            f"Status: {resp.status_code}"
        )
        body = resp.content.decode("utf-8")
        # Защитные маркеры из template'а:
        assert "bi-cpu" in body, "icon Bootstrap missing"
        assert "Устройства IoT" in body, "page header missing"

    def test_device_list_empty_state(self):
        """Empty tenant видит empty-state, не 500."""
        c, _ = _login_admin()
        resp = c.get("/iot/devices/")
        assert resp.status_code == 200
        body = resp.content.decode("utf-8")
        # Должен быть empty_state partial либо таблица
        assert ("Нет устройств IoT" in body) or ("<table" in body), (
            "expected empty state or table"
        )
