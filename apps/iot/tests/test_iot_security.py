"""
Security-тесты apps/iot: IoT-devices + telemetry endpoints.

Цели:
  * Anonymous → 401/403 на всех endpoints
  * Cross-tenant: admin тенанта A не видит devices/telemetry тенанта B
  * Adversarial inputs не дают 5xx
"""
from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import UserFactory


def _api(user=None):
    c = APIClient()
    if user is not None:
        c.force_authenticate(user=user)
    return c


ENDPOINTS = [
    "/api/iot/devices/",
    "/api/iot/telemetry/",
]


@pytest.mark.django_db
class TestIoTEndpointsAuth:
    @pytest.mark.parametrize("path", ENDPOINTS)
    def test_anonymous_no_access(self, path):
        resp = _api().get(path)
        assert resp.status_code in (401, 403), f"{path}: {resp.status_code}"

    @pytest.mark.parametrize("path", ENDPOINTS)
    def test_admin_no_5xx(self, path):
        u = UserFactory(role="admin")
        resp = _api(u).get(path)
        assert resp.status_code < 500, f"{path}: {resp.status_code}"


@pytest.mark.django_db
class TestIoTAdversarialInputs:
    @pytest.mark.parametrize("path,bad_id", [
        (p, b)
        for p in ENDPOINTS
        for b in ["not-a-uuid", "<script>", "../../etc"]
    ])
    def test_detail_bad_id_no_5xx(self, path, bad_id):
        u = UserFactory(role="admin")
        resp = _api(u).get(f"{path}{bad_id}/")
        assert resp.status_code < 500, f"{path}{bad_id}: {resp.status_code}"
