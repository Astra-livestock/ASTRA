"""Базовые тесты моделей и сервисов apps.feed."""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.feed.models import (
    FeedBatch,
    FeedItem,
    FeedStockBalance,
    FeedStockMovement,
    FeedSupplier,
    FeedWarehouse,
)
from apps.feed.services import (
    IssueRequest,
    days_remaining,
    feed_horizon_summary,
    fifo_issue,
    record_purchase,
    total_stock,
)


@pytest.fixture
def setup_basic(db):
    tenant = TenantFactory()
    user = UserFactory(tenant=tenant, role="zootech")
    item = FeedItem.objects.create(
        sku="GR-01", name="Овёс", feed_type=FeedItem.FeedType.GRAIN,
        unit=FeedItem.Unit.KG, tenant=tenant,
    )
    supplier = FeedSupplier.objects.create(name="ООО Поставщик", tenant=tenant)
    warehouse = FeedWarehouse.objects.create(name="Склад №1", tenant=tenant)
    return {"tenant": tenant, "user": user, "item": item,
            "supplier": supplier, "warehouse": warehouse}


@pytest.mark.django_db
class TestFeedItem:
    def test_unique_sku_per_tenant(self, setup_basic):
        FeedItem.objects.create(
            sku="DUP", name="A", tenant=setup_basic["tenant"],
            feed_type=FeedItem.FeedType.GRAIN, unit=FeedItem.Unit.KG,
        )
        with pytest.raises(Exception):
            FeedItem.objects.create(
                sku="DUP", name="B", tenant=setup_basic["tenant"],
                feed_type=FeedItem.FeedType.GRAIN, unit=FeedItem.Unit.KG,
            )

    def test_same_sku_different_tenants_ok(self, setup_basic):
        # SKU уникален per-tenant — другая ферма может иметь свой SKU "DUP".
        other = TenantFactory()
        FeedItem.objects.create(
            sku="X1", name="A", tenant=setup_basic["tenant"],
            feed_type=FeedItem.FeedType.GRAIN, unit=FeedItem.Unit.KG,
        )
        FeedItem.objects.create(
            sku="X1", name="A2", tenant=other,
            feed_type=FeedItem.FeedType.GRAIN, unit=FeedItem.Unit.KG,
        )


@pytest.mark.django_db
class TestPurchase:
    def test_purchase_creates_movement_and_balance(self, setup_basic):
        s = setup_basic
        batch = FeedBatch.objects.create(
            feed_item=s["item"], supplier=s["supplier"],
            batch_number="B-001",
            initial_quantity=Decimal("0"),
            unit_cost=Decimal("15.00"),
            tenant=s["tenant"],
        )
        movement = record_purchase(
            batch=batch, warehouse=s["warehouse"],
            quantity=Decimal("100"), unit="kg", unit_cost=Decimal("15.00"),
            user=s["user"],
        )
        assert movement.movement_type == FeedStockMovement.MovementType.PURCHASE
        balance = FeedStockBalance.objects.get(batch=batch, warehouse=s["warehouse"])
        assert balance.quantity == Decimal("100.000")

    def test_purchase_total_cost_calculated(self, setup_basic):
        s = setup_basic
        batch = FeedBatch.objects.create(
            feed_item=s["item"], batch_number="B-002",
            unit_cost=Decimal("10"), tenant=s["tenant"],
        )
        m = record_purchase(
            batch=batch, warehouse=s["warehouse"],
            quantity=Decimal("50"), unit="kg", unit_cost=Decimal("10"),
            user=s["user"],
        )
        assert m.total_cost == Decimal("500.00")


@pytest.mark.django_db
class TestFifoIssue:
    def test_fifo_takes_oldest_expiry_first(self, setup_basic):
        s = setup_basic
        # Партия 1 — срок до сегодня + 30 дн
        b1 = FeedBatch.objects.create(
            feed_item=s["item"], batch_number="OLD",
            expires_at=date.today() + timedelta(days=30),
            unit_cost=Decimal("10"),
            tenant=s["tenant"],
        )
        # Партия 2 — срок до сегодня + 90 дн
        b2 = FeedBatch.objects.create(
            feed_item=s["item"], batch_number="NEW",
            expires_at=date.today() + timedelta(days=90),
            unit_cost=Decimal("12"),
            tenant=s["tenant"],
        )
        record_purchase(batch=b1, warehouse=s["warehouse"], quantity=Decimal("50"),
                        unit="kg", unit_cost=Decimal("10"), user=s["user"])
        record_purchase(batch=b2, warehouse=s["warehouse"], quantity=Decimal("50"),
                        unit="kg", unit_cost=Decimal("12"), user=s["user"])

        movements = fifo_issue(IssueRequest(
            feed_item=s["item"], warehouse=s["warehouse"],
            quantity=Decimal("60"), movement_date=date.today(),
            user=s["user"],
        ))
        # Должны взять 50 из старой партии и 10 из новой.
        assert len(movements) == 2
        assert movements[0].batch == b1
        assert movements[0].quantity == Decimal("50")
        assert movements[1].batch == b2
        assert movements[1].quantity == Decimal("10")

    def test_insufficient_stock_raises(self, setup_basic):
        s = setup_basic
        batch = FeedBatch.objects.create(
            feed_item=s["item"], batch_number="X",
            unit_cost=Decimal("5"), tenant=s["tenant"],
        )
        record_purchase(batch=batch, warehouse=s["warehouse"], quantity=Decimal("10"),
                        unit="kg", unit_cost=Decimal("5"), user=s["user"])
        with pytest.raises(ValidationError):
            fifo_issue(IssueRequest(
                feed_item=s["item"], warehouse=s["warehouse"],
                quantity=Decimal("100"), movement_date=date.today(),
                user=s["user"],
            ))

    def test_quarantined_batch_skipped(self, setup_basic):
        s = setup_basic
        b1 = FeedBatch.objects.create(
            feed_item=s["item"], batch_number="QUAR", is_quarantined=True,
            unit_cost=Decimal("10"), tenant=s["tenant"],
        )
        b2 = FeedBatch.objects.create(
            feed_item=s["item"], batch_number="OK",
            unit_cost=Decimal("10"), tenant=s["tenant"],
        )
        record_purchase(batch=b1, warehouse=s["warehouse"], quantity=Decimal("100"),
                        unit="kg", unit_cost=Decimal("10"), user=s["user"])
        record_purchase(batch=b2, warehouse=s["warehouse"], quantity=Decimal("100"),
                        unit="kg", unit_cost=Decimal("10"), user=s["user"])
        movements = fifo_issue(IssueRequest(
            feed_item=s["item"], warehouse=s["warehouse"],
            quantity=Decimal("50"), movement_date=date.today(),
            user=s["user"],
        ))
        # Карантинная партия игнорируется, всё списано из b2.
        assert all(m.batch == b2 for m in movements)


@pytest.mark.django_db
class TestForecast:
    def test_total_stock_aggregates_balances(self, setup_basic):
        s = setup_basic
        batch = FeedBatch.objects.create(
            feed_item=s["item"], batch_number="A",
            unit_cost=Decimal("10"), tenant=s["tenant"],
        )
        record_purchase(batch=batch, warehouse=s["warehouse"], quantity=Decimal("250"),
                        unit="kg", unit_cost=Decimal("10"), user=s["user"])
        assert total_stock(tenant=s["tenant"], feed_item=s["item"]) == Decimal("250.000")

    def test_days_remaining_with_no_consumption_is_none(self, setup_basic):
        s = setup_basic
        batch = FeedBatch.objects.create(
            feed_item=s["item"], batch_number="A",
            unit_cost=Decimal("10"), tenant=s["tenant"],
        )
        record_purchase(batch=batch, warehouse=s["warehouse"], quantity=Decimal("100"),
                        unit="kg", unit_cost=Decimal("10"), user=s["user"])
        assert days_remaining(tenant=s["tenant"], feed_item=s["item"]) is None

    def test_days_remaining_with_known_consumption(self, setup_basic):
        s = setup_basic
        batch = FeedBatch.objects.create(
            feed_item=s["item"], batch_number="B",
            unit_cost=Decimal("10"), tenant=s["tenant"],
        )
        record_purchase(batch=batch, warehouse=s["warehouse"], quantity=Decimal("300"),
                        unit="kg", unit_cost=Decimal("10"), user=s["user"])
        # 30 дней назад выдали 30 кг → 1 кг/день среднее → 300 кг хватит на 300 дн.
        # Используем service напрямую: создаём issue в прошлом.
        FeedStockMovement.objects.create(
            movement_type=FeedStockMovement.MovementType.ISSUE,
            batch=batch, warehouse=s["warehouse"],
            quantity=Decimal("30"), unit="kg",
            unit_cost=Decimal("10"), total_cost=Decimal("300"),
            movement_date=date.today() - timedelta(days=15),
            tenant=s["tenant"],
        )
        FeedStockBalance.objects.filter(batch=batch).update(quantity=Decimal("270"))
        days = days_remaining(tenant=s["tenant"], feed_item=s["item"])
        assert days is not None
        assert days >= 100  # 30 кг за 30 дн → 1 кг/день; 270/1 = 270 дн (в окрестности)


@pytest.mark.django_db
class TestHorizon:
    def test_horizon_summary_returns_per_item(self, setup_basic):
        s = setup_basic
        item2 = FeedItem.objects.create(
            sku="GR-02", name="Сено", feed_type=FeedItem.FeedType.HAY,
            unit=FeedItem.Unit.KG, tenant=s["tenant"],
        )
        FeedBatch.objects.create(
            feed_item=s["item"], batch_number="A",
            unit_cost=Decimal("10"), tenant=s["tenant"],
        )
        FeedBatch.objects.create(
            feed_item=item2, batch_number="B",
            unit_cost=Decimal("5"), tenant=s["tenant"],
        )
        summary = feed_horizon_summary(tenant=s["tenant"])
        names = {row["name"] for row in summary}
        assert "Овёс" in names and "Сено" in names
