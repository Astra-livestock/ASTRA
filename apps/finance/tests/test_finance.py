"""Тесты apps.finance: модели, сервисы, расчёт себестоимости, immutability."""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from apps.accounts.tests.factories import TenantFactory
from apps.core.tests.factories import (
    AnimalFactory,
    HousingGroupFactory,
    LocationFactory,
    SpeciesFactory,
)
from apps.finance.models import (
    CostCategory,
    CostCenter,
    RevenueEntry,
)
from apps.finance.services import (
    CostCalculatorService,
    DistributorService,
    FinancialDashboardService,
    ensure_defaults,
    record_correction,
    record_feed_cost,
    record_revenue,
    record_vet_cost,
)


@pytest.fixture
def tenant(db):
    t = TenantFactory(default_currency="RUB")
    ensure_defaults(t)
    return t


@pytest.mark.django_db
class TestEnsureDefaults:
    def test_creates_categories_and_overhead_center(self, tenant):
        codes = set(CostCategory.objects.filter(tenant=tenant).values_list("code", flat=True))
        assert {"FEED", "LABOR", "VET", "DEATH"}.issubset(codes)
        assert CostCenter.objects.filter(tenant=tenant, code="FARM").exists()


@pytest.mark.django_db
class TestRecordCost:
    def test_feed_cost_creates_entry(self, tenant):
        loc = LocationFactory(tenant=tenant)
        species = SpeciesFactory()
        group = HousingGroupFactory(tenant=tenant, location=loc, species=species)
        entry = record_feed_cost(
            tenant=tenant, housing_group=group,
            amount=Decimal("500"), currency="RUB",
            event_date=date.today(), description="test",
        )
        assert entry is not None
        assert entry.amount == Decimal("500")
        assert entry.category.code == "FEED"
        assert entry.target_group == group

    def test_zero_amount_returns_none(self, tenant):
        result = record_feed_cost(
            tenant=tenant, amount=Decimal("0"), currency="RUB",
            event_date=date.today(),
        )
        assert result is None

    def test_idempotency_same_key_returns_same_entry(self, tenant):
        from uuid import uuid4
        key = uuid4()
        e1 = record_vet_cost(
            tenant=tenant, amount=Decimal("100"), currency="RUB",
            event_date=date.today(), idempotency_key=key,
        )
        e2 = record_vet_cost(
            tenant=tenant, amount=Decimal("999"), currency="RUB",
            event_date=date.today(), idempotency_key=key,
        )
        # Идемпотентность: второй вызов вернёт ту же запись, не создаст новую.
        assert e1.id == e2.id
        assert e1.amount == Decimal("100")  # неизменно


@pytest.mark.django_db
class TestImmutability:
    def test_delete_raises(self, tenant):
        e = record_feed_cost(
            tenant=tenant, amount=Decimal("10"), currency="RUB",
            event_date=date.today(),
        )
        with pytest.raises(ValueError):
            e.delete()

    def test_modify_amount_raises(self, tenant):
        e = record_feed_cost(
            tenant=tenant, amount=Decimal("10"), currency="RUB",
            event_date=date.today(),
        )
        e.amount = Decimal("999")
        with pytest.raises(ValueError):
            e.save()


@pytest.mark.django_db
class TestCorrection:
    def test_correction_marks_original_inactive(self, tenant):
        original = record_feed_cost(
            tenant=tenant, amount=Decimal("100"), currency="RUB",
            event_date=date.today(),
        )
        correction = record_correction(
            original=original, new_amount=Decimal("150"),
            reason="ошибка ввода",
        )
        original.refresh_from_db()
        assert original.is_effective is False
        assert correction.corrects_id == original.id


@pytest.mark.django_db
class TestCostCalculator:
    def test_for_group_sums_direct_entries(self, tenant):
        loc = LocationFactory(tenant=tenant)
        species = SpeciesFactory()
        group = HousingGroupFactory(tenant=tenant, location=loc, species=species)
        # Активные животные нужны для корректного per_head.
        AnimalFactory(tenant=tenant, current_group=group, species=species)
        AnimalFactory(tenant=tenant, current_group=group, species=species)

        record_feed_cost(
            tenant=tenant, housing_group=group,
            amount=Decimal("300"), currency="RUB",
            event_date=date.today(),
        )
        record_feed_cost(
            tenant=tenant, housing_group=group,
            amount=Decimal("200"), currency="RUB",
            event_date=date.today(),
        )
        total = CostCalculatorService.for_group(
            group, period_from=date.today() - timedelta(days=1),
            period_to=date.today() + timedelta(days=1),
        )
        assert total == Decimal("500")

    def test_for_group_excludes_corrected_entries(self, tenant):
        loc = LocationFactory(tenant=tenant)
        species = SpeciesFactory()
        group = HousingGroupFactory(tenant=tenant, location=loc, species=species)
        e = record_feed_cost(
            tenant=tenant, housing_group=group,
            amount=Decimal("100"), currency="RUB",
            event_date=date.today(),
        )
        # Создаём correction → original becomes is_effective=False.
        record_correction(original=e, new_amount=Decimal("200"), reason="r")
        # В сумму войдёт только correction (100 разница), не включаем оригинал.
        total = CostCalculatorService.for_group(
            group, period_from=date.today() - timedelta(days=1),
            period_to=date.today() + timedelta(days=1),
        )
        assert total == Decimal("100")  # = correction amount


@pytest.mark.django_db
class TestDistributor:
    def test_equal_by_head_creates_allocations(self, tenant):
        loc = LocationFactory(tenant=tenant)
        species = SpeciesFactory()
        group = HousingGroupFactory(tenant=tenant, location=loc, species=species)
        AnimalFactory(tenant=tenant, current_group=group, species=species)
        AnimalFactory(tenant=tenant, current_group=group, species=species)
        AnimalFactory(tenant=tenant, current_group=group, species=species)

        cost_entry = record_feed_cost(
            tenant=tenant, housing_group=None,
            amount=Decimal("300"), currency="RUB",
            event_date=date.today(),
        )
        allocations = DistributorService.distribute_equal_by_head(
            cost_entry=cost_entry, group=group,
        )
        assert len(allocations) == 3
        assert sum(a.allocated_amount for a in allocations) == Decimal("300.00")


@pytest.mark.django_db
class TestRevenue:
    def test_record_revenue(self, tenant):
        rev = record_revenue(
            tenant=tenant,
            source=RevenueEntry.Source.MILK_SALE,
            amount=Decimal("5000"),
            currency="RUB",
            event_date=date.today(),
            quantity=Decimal("250"),
            unit="l",
        )
        assert rev.amount == Decimal("5000")
        assert rev.source == RevenueEntry.Source.MILK_SALE


@pytest.mark.django_db
class TestDashboard:
    def test_summary_returns_margin(self, tenant):
        record_feed_cost(
            tenant=tenant, amount=Decimal("100"), currency="RUB",
            event_date=date.today(),
        )
        record_revenue(
            tenant=tenant, source=RevenueEntry.Source.MILK_SALE,
            amount=Decimal("500"), currency="RUB",
            event_date=date.today(),
        )
        summary = FinancialDashboardService.summary(
            tenant,
            period_from=date.today() - timedelta(days=1),
            period_to=date.today() + timedelta(days=1),
        )
        assert summary["total_cost"] == Decimal("100")
        assert summary["total_revenue"] == Decimal("500")
        assert summary["margin"] == Decimal("400")
