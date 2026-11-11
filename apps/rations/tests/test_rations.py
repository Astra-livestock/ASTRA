"""Тесты apps.rations: рационы, назначения, выдача с FIFO + создание CostEntry."""
from datetime import date
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.tests.factories import (
    AnimalFactory,
    HousingGroupFactory,
    LocationFactory,
    SpeciesFactory,
)
from apps.feed.models import FeedBatch, FeedItem, FeedWarehouse
from apps.feed.services import record_purchase
from apps.rations.models import Ration, RationAssignment, RationLine
from apps.rations.services import FeedingRequest, feed_group


@pytest.fixture
def setup_full(db):
    tenant = TenantFactory()
    user = UserFactory(tenant=tenant, role="zootech")
    species = SpeciesFactory()
    loc = LocationFactory(tenant=tenant)
    group = HousingGroupFactory(tenant=tenant, location=loc, species=species)
    # 5 активных животных в группе
    for _ in range(5):
        AnimalFactory(tenant=tenant, current_group=group, species=species)

    item = FeedItem.objects.create(
        sku="OVES", name="Овёс", feed_type=FeedItem.FeedType.GRAIN,
        unit=FeedItem.Unit.KG, tenant=tenant,
    )
    warehouse = FeedWarehouse.objects.create(name="Главный", tenant=tenant)
    batch = FeedBatch.objects.create(
        feed_item=item, batch_number="B-1", unit_cost=Decimal("20"),
        tenant=tenant,
    )
    record_purchase(batch=batch, warehouse=warehouse, quantity=Decimal("1000"),
                    unit="kg", unit_cost=Decimal("20"), user=user)

    ration = Ration.objects.create(
        name="Базовый", target_status=Ration.TargetStatus.MAINTENANCE,
        tenant=tenant,
    )
    RationLine.objects.create(
        ration=ration, feed_item=item,
        quantity_per_head_per_day=Decimal("2.0"), unit="kg",
        tenant=tenant,
    )
    assignment = RationAssignment.objects.create(
        ration=ration, housing_group=group,
        start_date=date.today(),
        tenant=tenant,
        assigned_by=user,
    )
    return {
        "tenant": tenant, "user": user, "group": group, "ration": ration,
        "warehouse": warehouse, "item": item, "batch": batch,
        "assignment": assignment,
    }


@pytest.mark.django_db
class TestRationFeed:
    def test_feed_group_creates_feeding_record(self, setup_full):
        s = setup_full
        feeding = feed_group(FeedingRequest(
            assignment=s["assignment"],
            warehouse=s["warehouse"],
            fed_at=date.today(),
            user=s["user"],
        ))
        assert feeding.head_count == 5
        # 5 голов × 2 кг × 1 день × 20 цена = 200
        assert feeding.actual_cost == Decimal("200.00")

    def test_feed_group_creates_cost_entry(self, setup_full):
        s = setup_full
        feeding = feed_group(FeedingRequest(
            assignment=s["assignment"],
            warehouse=s["warehouse"],
            fed_at=date.today(),
            user=s["user"],
        ))
        from apps.finance.models import CostEntry
        # CostEntry должна быть создана сервисом feed_group → record_feed_cost.
        entries = CostEntry.objects.filter(
            tenant=s["tenant"],
            source=CostEntry.Source.FEEDING,
            target_group=s["group"],
        )
        assert entries.exists()
        entry = entries.first()
        assert entry.amount == feeding.actual_cost

    def test_feed_group_decreases_stock(self, setup_full):
        s = setup_full
        from apps.feed.models import FeedStockBalance
        feed_group(FeedingRequest(
            assignment=s["assignment"],
            warehouse=s["warehouse"],
            fed_at=date.today(),
            user=s["user"],
        ))
        balance = FeedStockBalance.objects.get(
            batch=s["batch"], warehouse=s["warehouse"],
        )
        # Было 1000 кг, выдали 5×2=10 кг → 990 кг.
        assert balance.quantity == Decimal("990.000")

    def test_feed_group_inactive_assignment_raises(self, setup_full):
        s = setup_full
        s["assignment"].is_active = False
        s["assignment"].save()
        with pytest.raises(ValidationError):
            feed_group(FeedingRequest(
                assignment=s["assignment"],
                warehouse=s["warehouse"],
                fed_at=date.today(),
                user=s["user"],
            ))

    def test_feed_group_empty_ration_raises(self, setup_full):
        s = setup_full
        s["ration"].lines.all().delete()
        with pytest.raises(ValidationError):
            feed_group(FeedingRequest(
                assignment=s["assignment"],
                warehouse=s["warehouse"],
                fed_at=date.today(),
                user=s["user"],
            ))


@pytest.mark.django_db
class TestRationAssignmentValidation:
    def test_end_before_start_raises(self, setup_full):
        s = setup_full
        a = RationAssignment(
            ration=s["ration"], housing_group=s["group"],
            start_date=date(2026, 5, 5),
            end_date=date(2026, 5, 1),
            tenant=s["tenant"],
        )
        with pytest.raises(ValidationError):
            a.full_clean()

    def test_head_count_uses_override(self, setup_full):
        s = setup_full
        s["assignment"].head_count_override = 3
        s["assignment"].save()
        assert s["assignment"].head_count() == 3

    def test_head_count_default_uses_active_animals(self, setup_full):
        s = setup_full
        assert s["assignment"].head_count() == 5
