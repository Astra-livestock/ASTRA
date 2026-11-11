"""Эквивалентность агрегатного feed_horizon_summary эталонной per-item
математике (total_stock / average_daily_consumption / days_remaining)
+ потолок числа запросов + регрессия виджета дашборда.

Контекст: feed_horizon_summary переписан с пары запросов на каждый корм на
2 группирующих запроса. Старый виджет дашборда вызывал days_remaining
позиционно при keyword-only сигнатуре — TypeError глотался except'ом, и
виджет «корма заканчиваются» всегда был пуст. Тесты ловят возврат обеих проблем.
"""
from datetime import date
from decimal import Decimal

import pytest
from django.test import Client

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.feed.models import FeedBatch, FeedItem, FeedWarehouse
from apps.feed.services import (
    IssueRequest,
    average_daily_consumption,
    days_remaining,
    feed_horizon_summary,
    fifo_issue,
    record_purchase,
    total_stock,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def farm(db):
    tenant = TenantFactory()
    user = UserFactory(tenant=tenant, role="zootech")
    warehouse = FeedWarehouse.objects.create(name="Склад", tenant=tenant)

    def make_item(sku, name, *, stock=Decimal("0"), issued=Decimal("0")):
        item = FeedItem.objects.create(
            sku=sku, name=name, tenant=tenant,
            feed_type=FeedItem.FeedType.GRAIN, unit=FeedItem.Unit.KG,
        )
        batch = FeedBatch.objects.create(
            feed_item=item, batch_number=f"B-{sku}",
            unit_cost=Decimal("10"), tenant=tenant,
        )
        if stock > 0:
            record_purchase(
                batch=batch, warehouse=warehouse, quantity=stock,
                unit="kg", unit_cost=Decimal("10"), user=user,
            )
        if issued > 0:
            fifo_issue(IssueRequest(
                feed_item=item, warehouse=warehouse,
                quantity=issued, movement_date=date.today(), user=user,
            ))
        return item

    items = {
        # Обычный корм: остаток + расход → days = int(stock/daily).
        "regular": make_item("EQ-1", "Овёс обычный", stock=Decimal("100"), issued=Decimal("30")),
        # Без расхода → daily 0 → days None (нечего экстраполировать).
        "no_issue": make_item("EQ-2", "Сено без расхода", stock=Decimal("50")),
        # Всё списано → stock 0 при ненулевом расходе → days 0.
        "depleted": make_item("EQ-3", "Комбикорм пустой", stock=Decimal("20"), issued=Decimal("20")),
        # Критичный: маленький остаток + расход → days < 14, попадает в виджет.
        "critical": make_item("EQ-4", "Критичный корм", stock=Decimal("10"), issued=Decimal("9")),
    }
    return {"tenant": tenant, "user": user, "warehouse": warehouse, "items": items}


class TestHorizonEquivalence:
    def test_summary_matches_per_item_reference(self, farm):
        """Каждая строка summary == эталонному расчёту per-item функциями."""
        tenant = farm["tenant"]
        rows = {r["feed_item_id"]: r for r in feed_horizon_summary(tenant=tenant)}
        assert len(rows) == 4

        for item in farm["items"].values():
            row = rows[str(item.id)]
            assert row["stock"] == total_stock(tenant=tenant, feed_item=item)
            assert row["daily"] == average_daily_consumption(tenant=tenant, feed_item=item)
            assert row["days_remaining"] == days_remaining(tenant=tenant, feed_item=item)

    def test_summary_shape_and_values(self, farm):
        tenant = farm["tenant"]
        rows = {r["name"]: r for r in feed_horizon_summary(tenant=tenant)}

        assert rows["Овёс обычный"]["stock"] == Decimal("70.000")
        assert rows["Овёс обычный"]["daily"] == Decimal("1.000")
        assert rows["Овёс обычный"]["days_remaining"] == 70

        assert rows["Сено без расхода"]["days_remaining"] is None
        assert rows["Комбикорм пустой"]["days_remaining"] == 0

    def test_summary_query_ceiling(self, farm, django_assert_num_queries):
        """3 запроса (items + 2 агрегата) независимо от числа кормов."""
        with django_assert_num_queries(3):
            feed_horizon_summary(tenant=farm["tenant"])


class TestDashboardFeedWidget:
    def test_dashboard_shows_critical_feed(self, farm):
        """Регрессия: виджет «корма заканчиваются» реально показывает корм."""
        client = Client()
        client.force_login(farm["user"])
        resp = client.get("/")
        assert resp.status_code == 200
        assert "Корма на исходе" in resp.content.decode("utf-8")
