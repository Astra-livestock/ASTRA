"""
Security + contracts тесты apps/feed: склад кормов, FIFO.

Цели:
  * Anonymous → 401/403 на всех endpoints
  * Cross-tenant: admin тенанта A не видит feed-items/batches/movements тенанта B
  * Adversarial UUID → 4xx, не 5xx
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
    "/api/feed-items/",
    "/api/feed-suppliers/",
    "/api/feed-warehouses/",
    "/api/feed-batches/",
    "/api/feed-movements/",
    "/api/feed-balances/",
]


@pytest.mark.django_db
class TestFeedEndpointsAuth:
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
class TestFeedAdversarialInputs:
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
class TestFeedTenantIsolation:
    def test_feed_items_filtered_by_tenant(self):
        from apps.feed.models import FeedItem
        tenant_a = TenantFactory()
        tenant_b = TenantFactory()
        admin_a = UserFactory(tenant=tenant_a, role="admin")
        # FeedItem уникален по (tenant, sku) и (tenant, name) — поля sku/name, не code.
        # Раньше здесь было code=... под try/except→skip, из-за чего ассерт изоляции
        # никогда не исполнялся (false-green). Чиним: реальные поля + жёсткий ассерт.
        fi_a = FeedItem.objects.create(tenant=tenant_a, name="ItemA", sku="A-1")
        fi_b = FeedItem.objects.create(tenant=tenant_b, name="ItemB", sku="B-1")
        resp = _api(admin_a).get("/api/feed-items/")
        assert resp.status_code == 200, f"admin feed-items: {resp.status_code} {resp.content[:200]}"
        data = resp.json()
        items = data.get("results", data if isinstance(data, list) else [])
        ids = {str(x.get("id")) for x in items}
        assert str(fi_a.id) in ids
        assert str(fi_b.id) not in ids, "Tenant isolation leak in feed-items"
