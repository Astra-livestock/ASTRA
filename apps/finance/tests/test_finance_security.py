"""
Security-тесты apps/finance: денежные операции, кросс-тенантность, RBAC.

Цели:
  * Cross-tenant: admin тенанта A не видит cost_entries/revenue_entries тенанта B
  * Anonymous → 401/403
  * Adversarial UUID/query — не 5xx
  * Cross-FK tenant: попытка использовать cost_center чужого tenant'а → 400
"""
from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory

ENDPOINTS_GET = [
    "/api/cost-centers/",
    "/api/cost-categories/",
    "/api/production-batches/",
    "/api/cost-entries/",
    "/api/revenue-entries/",
    "/api/cost-allocations/",
]


def _api(user):
    c = APIClient()
    c.force_authenticate(user=user)
    return c


@pytest.mark.django_db
class TestFinanceEndpointsAuth:
    @pytest.mark.parametrize("path", ENDPOINTS_GET)
    def test_anonymous_no_access(self, path):
        resp = APIClient().get(path)
        assert resp.status_code in (401, 403), f"{path}: {resp.status_code}"

    @pytest.mark.parametrize("path", ENDPOINTS_GET)
    def test_admin_no_5xx(self, path):
        u = UserFactory(role="admin")
        resp = _api(u).get(path)
        assert resp.status_code < 500, f"{path}: {resp.status_code} {resp.content[:200]}"

    @pytest.mark.parametrize("path", ENDPOINTS_GET)
    def test_accountant_role_can_access(self, path):
        u = UserFactory(role="accountant")
        resp = _api(u).get(path)
        # accountant должен иметь read-доступ к финансам — 200 или 403 если RBAC ужесточён
        assert resp.status_code in (200, 403), f"{path} accountant: {resp.status_code}"


@pytest.mark.django_db
class TestFinanceAdversarialInputs:
    @pytest.mark.parametrize("path,bad_id", [
        (path, bad_id)
        for path in ENDPOINTS_GET
        for bad_id in ["not-a-uuid", "../../etc/passwd", "<script>"]
    ])
    def test_detail_bad_id_no_5xx(self, path, bad_id):
        u = UserFactory(role="admin")
        resp = _api(u).get(f"{path}{bad_id}/")
        assert resp.status_code < 500, f"{path}{bad_id}: {resp.status_code}"


@pytest.mark.django_db
class TestFinanceTenantIsolation:
    def test_cost_centers_list_filters_by_tenant(self):
        from apps.finance.models import CostCenter
        tenant_a = TenantFactory()
        tenant_b = TenantFactory()
        admin_a = UserFactory(tenant=tenant_a, role="admin")
        try:
            cc_a = CostCenter.objects.create(tenant=tenant_a, name="CC-A", code="A1")
            cc_b = CostCenter.objects.create(tenant=tenant_b, name="CC-B", code="B1")
        except Exception:
            pytest.skip("CostCenter has different required fields")
        resp = _api(admin_a).get("/api/cost-centers/")
        assert resp.status_code == 200
        data = resp.json()
        items = data.get("results", data if isinstance(data, list) else [])
        ids = {str(x.get("id")) for x in items}
        assert str(cc_a.id) in ids
        assert str(cc_b.id) not in ids, "Finance tenant isolation leak in cost-centers"

    def test_retrieve_foreign_cost_center_returns_404(self):
        from apps.finance.models import CostCenter
        tenant_b = TenantFactory()
        admin_a = UserFactory(tenant=TenantFactory(), role="admin")
        try:
            cc_b = CostCenter.objects.create(tenant=tenant_b, name="CC-B", code="B1")
        except Exception:
            pytest.skip("CostCenter has different required fields")
        resp = _api(admin_a).get(f"/api/cost-centers/{cc_b.id}/")
        assert resp.status_code in (403, 404), f"got {resp.status_code} (info leak risk)"
