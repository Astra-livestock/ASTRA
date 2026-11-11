"""
Security + contracts тесты apps/rations: рационы, назначения, кормления.
"""
from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory


def _api(user=None):
    c = APIClient()
    if user is not None:
        c.force_authenticate(user=user)
    return c


ENDPOINTS = [
    "/api/rations/",
    "/api/ration-lines/",
    "/api/ration-assignments/",
    "/api/feeding-records/",
]


@pytest.mark.django_db
class TestRationsEndpointsAuth:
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
class TestRationsAdversarialInputs:
    @pytest.mark.parametrize("path,bad_id", [
        (p, b)
        for p in ENDPOINTS
        for b in ["not-a-uuid", "<script>"]
    ])
    def test_detail_bad_id_no_5xx(self, path, bad_id):
        u = UserFactory(role="admin")
        resp = _api(u).get(f"{path}{bad_id}/")
        assert resp.status_code < 500, f"{path}{bad_id}: {resp.status_code}"


@pytest.mark.django_db
class TestRationsTenantIsolation:
    def test_rations_filtered_by_tenant(self):
        from apps.rations.models import Ration
        tenant_a = TenantFactory()
        tenant_b = TenantFactory()
        admin_a = UserFactory(tenant=tenant_a, role="admin")
        # Ration уникален по (tenant, name); поля code нет. Раньше code=... под
        # try/except→skip делал ассерт изоляции недостижимым (false-green). Чиним.
        r_a = Ration.objects.create(tenant=tenant_a, name="RA")
        r_b = Ration.objects.create(tenant=tenant_b, name="RB")
        resp = _api(admin_a).get("/api/rations/")
        assert resp.status_code == 200, f"admin rations: {resp.status_code} {resp.content[:200]}"
        data = resp.json()
        items = data.get("results", data if isinstance(data, list) else [])
        ids = {str(x.get("id")) for x in items}
        assert str(r_a.id) in ids
        assert str(r_b.id) not in ids, "Tenant isolation leak in rations"
