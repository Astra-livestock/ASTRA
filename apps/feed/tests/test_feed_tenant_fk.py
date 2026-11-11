"""
Security: cross-tenant FK injection через DRF write-эндпоинты apps.feed.

Угроза: ViewSet фильтрует queryset по tenant и проставляет tenant в perform_create,
НО если сериализатор принимает FK (feed_item/supplier/batch/warehouse) без
tenant-фильтрации queryset, админ тенанта A может создать объект, ссылающийся на
сущность тенанта B (cross-tenant связь / утечка). Защита — TenantFilteredSerializerMixin
(фильтрует queryset FK по tenant → DRF 400 "object does not exist" + full_clean()).

Эти тесты падают на коде БЕЗ миксина (объект чужого тенанта принимается, 201) и
проходят после добавления миксина (400).
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.feed.models import FeedBatch, FeedItem, FeedWarehouse


def _api(user):
    c = APIClient()
    c.force_authenticate(user=user)
    return c


@pytest.mark.django_db
class TestFeedCrossTenantFKInjection:
    def setup_method(self):
        self.tenant_a = TenantFactory()
        self.tenant_b = TenantFactory()
        self.admin_a = UserFactory(tenant=self.tenant_a, role="admin")
        # Ресурсы тенанта B — НЕ должны быть доступны для связывания из A
        self.item_b = FeedItem.objects.create(tenant=self.tenant_b, sku="B-SKU", name="КормB")
        self.wh_b = FeedWarehouse.objects.create(tenant=self.tenant_b, name="СкладB")
        self.batch_b = FeedBatch.objects.create(
            tenant=self.tenant_b, feed_item=self.item_b, batch_number="BB-1",
            unit_cost=Decimal("1.0"),
        )

    def test_create_batch_with_foreign_feed_item_rejected(self):
        resp = _api(self.admin_a).post("/api/feed-batches/", {
            "feed_item": str(self.item_b.id),
            "batch_number": "X-1",
            "initial_quantity": "10",
            "unit_cost": "5",
        }, format="json")
        assert resp.status_code == 400, (
            f"cross-tenant feed_item принят ({resp.status_code}) — FK-injection! {resp.content[:200]}"
        )
        # И ничего не создалось в тенанте A с чужим feed_item
        assert not FeedBatch.objects.filter(tenant=self.tenant_a, feed_item=self.item_b).exists()

    def test_create_batch_with_foreign_supplier_rejected(self):
        from apps.feed.models import FeedSupplier
        sup_b = FeedSupplier.objects.create(tenant=self.tenant_b, name="ПоставщикB")
        item_a = FeedItem.objects.create(tenant=self.tenant_a, sku="A-SKU", name="КормA")
        resp = _api(self.admin_a).post("/api/feed-batches/", {
            "feed_item": str(item_a.id),
            "supplier": str(sup_b.id),
            "batch_number": "X-2",
            "initial_quantity": "10",
            "unit_cost": "5",
        }, format="json")
        assert resp.status_code == 400, (
            f"cross-tenant supplier принят ({resp.status_code}) — FK-injection! {resp.content[:200]}"
        )

    def test_create_movement_with_foreign_batch_rejected(self):
        resp = _api(self.admin_a).post("/api/feed-movements/", {
            "movement_type": "purchase",
            "batch": str(self.batch_b.id),
            "warehouse": str(self.wh_b.id),
            "quantity": "5",
            "unit": "kg",
            "movement_date": "2026-01-15",
        }, format="json")
        assert resp.status_code == 400, (
            f"cross-tenant batch/warehouse принят ({resp.status_code}) — FK-injection! {resp.content[:200]}"
        )

    def test_own_tenant_batch_still_works(self):
        # позитивный контроль: свой feed_item принимается (фикс не ломает happy-path)
        item_a = FeedItem.objects.create(tenant=self.tenant_a, sku="A-OK", name="КормAOk")
        resp = _api(self.admin_a).post("/api/feed-batches/", {
            "feed_item": str(item_a.id),
            "batch_number": "OWN-1",
            "initial_quantity": "10",
            "unit_cost": "5",
        }, format="json")
        assert resp.status_code in (201, 200), f"свой feed_item отклонён: {resp.status_code} {resp.content[:200]}"
