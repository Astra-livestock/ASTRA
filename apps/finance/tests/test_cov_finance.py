"""
Финансы, оставшиеся ветки: создание справочников через API (раньше 500),
связи только внутри хозяйства, себестоимость головы и кг привеса,
распределение по списку и по партии, запреты моделей и подписи.
"""
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

import pytest
from django.core.exceptions import ValidationError
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.tests.factories import AnimalFactory, HousingGroupFactory
from apps.events.tests.factories import WeighingRecordFactory
from apps.finance import services
from apps.finance.models import (
    BatchAnimal,
    CostAllocation,
    CostCategory,
    CostCenter,
    CostEntry,
    ProductionBatch,
    RevenueEntry,
)
from apps.veterinary.models import VeterinaryAction

pytestmark = pytest.mark.django_db
TODAY = date.today()
PERIOD = {"period_from": TODAY - timedelta(days=30), "period_to": TODAY}


@pytest.fixture
def tenant():
    tenant = TenantFactory(default_currency="RUB")
    services.ensure_defaults(tenant)
    return tenant


def feed_cost(tenant, amount="300", **kw):
    return services.record_feed_cost(tenant=tenant, amount=Decimal(amount), currency="RUB", event_date=TODAY, **kw)


class TestApi:
    def test_reference_data_created_without_author_field(self, tenant):
        api = APIClient()
        user = UserFactory(role="admin", tenant=tenant)
        api.force_authenticate(user)
        resp = api.post("/api/cost-centers/", {"code": "C1", "name": "Цех", "center_type": "group"}, format="json")
        assert resp.status_code == 201 and CostCenter.objects.get(code="C1").tenant == tenant
        category = CostCategory.objects.filter(tenant=tenant).first()
        resp = api.post("/api/cost-entries/", {"category": str(category.pk), "amount": "10", "currency": "RUB",
                                               "event_date": TODAY.isoformat()}, format="json")
        assert resp.status_code == 201 and CostEntry.objects.get(pk=resp.json()["id"]).recorded_by == user

    def test_foreign_parent_rejected(self, tenant):
        foreign = CostCenter.objects.create(code="X", name="Чужой", tenant=TenantFactory())
        with pytest.raises(ValidationError, match="другому хозяйству"):
            CostCenter.objects.create(code="Y", name="Свой", tenant=tenant, parent=foreign)


class TestCalculator:
    def test_per_head_and_per_kg(self, tenant):
        group = HousingGroupFactory(tenant=tenant)
        animals = [AnimalFactory(tenant=tenant, current_group=group, species=group.species) for _ in range(2)]
        feed_cost(tenant, "300", housing_group=group)
        assert services.CostCalculatorService.per_head_for_group(group, **PERIOD) == Decimal("150.00")
        assert services.CostCalculatorService.per_kg_gain_for_group(group, **PERIOD) is None  # нет привеса
        WeighingRecordFactory(animal=animals[0], weight=40, event_date=TODAY - timedelta(days=10))
        WeighingRecordFactory(animal=animals[0], weight=70, event_date=TODAY)
        WeighingRecordFactory(animal=animals[1], weight=50)  # одно взвешивание — не в счёт
        assert services.CostCalculatorService.per_kg_gain_for_group(group, **PERIOD) == Decimal("10.00")

    def test_empty_group(self, tenant):
        group = HousingGroupFactory(tenant=tenant)
        assert services.CostCalculatorService.per_kg_gain_for_group(group, **PERIOD) is None


class TestDistributorAndServices:
    def test_explicit_animals_batch_and_empty(self, tenant):
        entry = feed_cost(tenant, "100")
        animals = [AnimalFactory(tenant=tenant) for _ in range(2)]
        assert len(services.DistributorService.distribute_equal_by_head(cost_entry=entry, animals=animals)) == 2
        batch = ProductionBatch.objects.create(code="P1", name="Откорм", tenant=tenant, start_date=TODAY)
        BatchAnimal.objects.create(batch=batch, animal=animals[0], tenant=tenant)
        BatchAnimal.objects.create(batch=batch, animal=animals[1], tenant=tenant, left_at=TODAY)
        allocations = services.DistributorService.distribute_equal_by_head(cost_entry=entry, batch=batch)
        assert [a.allocated_amount for a in allocations] == [Decimal("100.00")]
        assert services.DistributorService.distribute_equal_by_head(cost_entry=entry) == []

    def test_missing_category_and_idempotent_revenue(self, tenant):
        with mock.patch.object(services, "ensure_defaults"), pytest.raises(LookupError):
            services._get_category(tenant, "NOPE")
        kwargs = {"tenant": tenant, "source": RevenueEntry.Source.MILK_SALE, "amount": Decimal("5"),
                  "currency": "RUB", "event_date": TODAY, "idempotency_key": "6f1c2c1e-0000-4000-8000-000000000001"}
        assert services.record_revenue(**kwargs) == services.record_revenue(**kwargs)

    def test_vet_signal_ignores_updates(self, tenant):
        from apps.finance.signals import culling_to_loss, vet_action_to_cost

        action = VeterinaryAction.objects.create(tenant=tenant, animal=AnimalFactory(tenant=tenant),
                                                 action_type="treatment", event_date=TODAY)
        vet_action_to_cost(VeterinaryAction, action, created=False)  # события неизменяемы: только защита
        culling_to_loss(None, action, created=False)
        assert not CostEntry.objects.filter(tenant=tenant).exists()


class TestModels:
    def test_labels_and_rules(self, tenant):
        entry = feed_cost(tenant, "60")
        animal = AnimalFactory(tenant=tenant)
        batch = ProductionBatch.objects.create(code="P2", name="Партия", tenant=tenant, start_date=TODAY)
        member = BatchAnimal.objects.create(batch=batch, animal=animal, tenant=tenant)
        revenue = services.record_revenue(tenant=tenant, source=RevenueEntry.Source.MILK_SALE, amount=Decimal("9"),
                                          currency="RUB", event_date=TODAY)
        allocation = CostAllocation.objects.create(cost_entry=entry, target_animal=animal, tenant=tenant,
                                                   allocated_amount=Decimal("60"))
        center, category = CostCenter.objects.filter(tenant=tenant).first(), entry.category
        assert all(str(obj) for obj in (center, category, batch, member, entry, revenue, allocation))
        for obj, field in ((entry, "amount"), (revenue, "amount"), (allocation, "allocated_amount")):
            setattr(obj, field, Decimal("-1"))
            with pytest.raises(ValidationError):
                obj.clean()
        with pytest.raises(ValueError):
            revenue.delete()
