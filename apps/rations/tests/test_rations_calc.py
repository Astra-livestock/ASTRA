"""
Расчётные (CALC) тесты apps.rations: стоимость рациона на голову/день.

daily_cost_per_head = quantity_per_head_per_day × unit_cost последней партии
(quantize до 0.01); без партии → 0. total_cost_per_head_per_day = сумма строк.
RationLine.clean() запрещает отрицательную норму.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from apps.accounts.tests.factories import TenantFactory
from apps.feed.models import FeedBatch, FeedItem
from apps.rations.models import Ration, RationLine


@pytest.mark.django_db
class TestRationCostCalc:
    def _line(self, tenant, sku, qty):
        fi = FeedItem.objects.create(tenant=tenant, sku=sku, name=f"Корм-{sku}")
        ration = Ration.objects.create(tenant=tenant, name=f"Рацион-{sku}")
        line = RationLine.objects.create(
            tenant=tenant, ration=ration, feed_item=fi,
            quantity_per_head_per_day=Decimal(qty),
        )
        return fi, ration, line

    def test_daily_cost_zero_without_batch(self):
        tenant = TenantFactory()
        _fi, ration, line = self._line(tenant, "OAT", "2")
        assert line.daily_cost_per_head() == Decimal("0")
        assert ration.total_cost_per_head_per_day == Decimal("0")

    def test_daily_cost_with_batch(self):
        tenant = TenantFactory()
        fi, ration, line = self._line(tenant, "HAY", "3")
        FeedBatch.objects.create(
            tenant=tenant, feed_item=fi, batch_number="B1",
            unit_cost=Decimal("10.0000"),
        )
        # 3 × 10 = 30.00
        assert line.daily_cost_per_head() == Decimal("30.00")
        assert ration.total_cost_per_head_per_day == Decimal("30.00")

    def test_latest_batch_price_wins(self):
        tenant = TenantFactory()
        fi, _ration, line = self._line(tenant, "GRN", "1")
        FeedBatch.objects.create(
            tenant=tenant, feed_item=fi, batch_number="OLD",
            unit_cost=Decimal("5.0000"), manufactured_at="2025-01-01",
        )
        FeedBatch.objects.create(
            tenant=tenant, feed_item=fi, batch_number="NEW",
            unit_cost=Decimal("8.0000"), manufactured_at="2026-01-01",
        )
        # берётся самая свежая партия → 1 × 8 = 8.00
        assert line.daily_cost_per_head() == Decimal("8.00")

    def test_total_cost_sums_multiple_lines(self):
        tenant = TenantFactory()
        ration = Ration.objects.create(tenant=tenant, name="Смешанный")
        for sku, qty, price in [("A", "2", "10"), ("B", "1", "20")]:
            fi = FeedItem.objects.create(tenant=tenant, sku=sku, name=f"К-{sku}")
            FeedBatch.objects.create(
                tenant=tenant, feed_item=fi, batch_number=f"BB-{sku}",
                unit_cost=Decimal(price),
            )
            RationLine.objects.create(
                tenant=tenant, ration=ration, feed_item=fi,
                quantity_per_head_per_day=Decimal(qty),
            )
        # 2×10 + 1×20 = 40.00
        assert ration.total_cost_per_head_per_day == Decimal("40.00")

    def test_negative_quantity_rejected(self):
        tenant = TenantFactory()
        fi = FeedItem.objects.create(tenant=tenant, sku="NEG", name="X")
        ration = Ration.objects.create(tenant=tenant, name="Отрицательный")
        line = RationLine(
            tenant=tenant, ration=ration, feed_item=fi,
            quantity_per_head_per_day=Decimal("-1"),
        )
        with pytest.raises(ValidationError):
            line.clean()
