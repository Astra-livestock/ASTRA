"""
Сигналы apps.finance: документируют контракт между событием и финансами.

Поведение по дизайну:
- vet_action и culling сами по себе НЕ создают CostEntry — у нас нет
  автоматической оценки стоимости лечения/убытка. Сигнал срабатывает,
  но record_vet_cost / record_death_loss возвращают None при amount<=0.
- Фактическая стоимость заносится оператором через UI (cost_entry_create)
  или вызовом record_vet_cost(amount=...). Только тогда CostEntry создаётся.

Эти тесты фиксируют именно такой контракт, чтобы случайное "вкл" автозаписи
с нулевой суммой не превратило финансовый журнал в свалку служебных строк.
"""
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.tests.factories import AnimalFactory
from apps.events.models import CullingDecision
from apps.finance.models import CostEntry
from apps.finance.services import (
    ensure_defaults,
    record_death_loss,
    record_vet_cost,
)
from apps.veterinary.models import VeterinaryAction


@pytest.fixture
def env(db):
    tenant = TenantFactory()
    user = UserFactory(tenant=tenant, role="vet")
    ensure_defaults(tenant)
    animal = AnimalFactory(tenant=tenant)
    return {"tenant": tenant, "user": user, "animal": animal}


@pytest.mark.django_db
def test_vet_action_signal_does_not_create_zero_entry(env):
    """Создание VeterinaryAction само по себе не должно засорять финансы."""
    e = env
    VeterinaryAction.objects.create(
        animal=e["animal"], event_date=date.today(),
        action_type=VeterinaryAction.ActionType.VACCINATION,
        recorded_by=e["user"], tenant=e["tenant"],
    )
    entries = CostEntry.objects.filter(
        tenant=e["tenant"], source=CostEntry.Source.VET_ACTION,
        target_animal=e["animal"],
    )
    # amount=0 → record_vet_cost возвращает None, запись не создаётся.
    assert entries.count() == 0


@pytest.mark.django_db
def test_record_vet_cost_creates_entry_when_amount_positive(env):
    """Когда оператор вводит реальную стоимость лечения — entry появляется."""
    e = env
    action = VeterinaryAction.objects.create(
        animal=e["animal"], event_date=date.today(),
        action_type=VeterinaryAction.ActionType.TREATMENT,
        recorded_by=e["user"], tenant=e["tenant"],
    )
    record_vet_cost(
        tenant=e["tenant"], animal=e["animal"],
        amount=Decimal("250"), currency="RUB",
        event_date=action.event_date,
        source_type="vet_action", source_id=action.id,
        idempotency_key=action.id,
    )
    entries = CostEntry.objects.filter(
        tenant=e["tenant"], source=CostEntry.Source.VET_ACTION,
        target_animal=e["animal"],
    )
    assert entries.count() == 1
    assert entries.first().amount == Decimal("250")


@pytest.mark.django_db
def test_culling_signal_does_not_create_zero_entry(env):
    """Создание CullingDecision не создаёт CostEntry с нулевой суммой."""
    e = env
    CullingDecision.objects.create(
        animal=e["animal"], event_date=date.today(),
        reason=CullingDecision.CullingReason.HEALTH,
        recorded_by=e["user"], tenant=e["tenant"],
    )
    entries = CostEntry.objects.filter(
        tenant=e["tenant"], source=CostEntry.Source.DEATH_LOSS,
        target_animal=e["animal"],
    )
    assert entries.count() == 0


@pytest.mark.django_db
def test_record_death_loss_creates_entry_when_amount_positive(env):
    """Балансовая стоимость падежа фиксируется явно."""
    e = env
    cull = CullingDecision.objects.create(
        animal=e["animal"], event_date=date.today(),
        reason=CullingDecision.CullingReason.HEALTH,
        recorded_by=e["user"], tenant=e["tenant"],
    )
    record_death_loss(
        tenant=e["tenant"], animal=e["animal"],
        amount=Decimal("12000"), currency="RUB",
        event_date=cull.event_date,
        source_type="culling_decision", source_id=cull.id,
        idempotency_key=cull.id,
    )
    entries = CostEntry.objects.filter(
        tenant=e["tenant"], source=CostEntry.Source.DEATH_LOSS,
        target_animal=e["animal"],
    )
    assert entries.count() == 1
    assert entries.first().amount == Decimal("12000")


@pytest.mark.django_db
def test_idempotent_record_does_not_duplicate(env):
    """Повторный record_vet_cost с тем же idempotency_key не задвоит запись."""
    e = env
    key = uuid4()
    record_vet_cost(
        tenant=e["tenant"], animal=e["animal"],
        amount=Decimal("100"), currency="RUB",
        event_date=date.today(),
        source_type="vet_action", idempotency_key=key,
    )
    record_vet_cost(
        tenant=e["tenant"], animal=e["animal"],
        amount=Decimal("999"), currency="RUB",
        event_date=date.today(),
        source_type="vet_action", idempotency_key=key,
    )
    entries = CostEntry.objects.filter(
        tenant=e["tenant"], source=CostEntry.Source.VET_ACTION,
        target_animal=e["animal"],
    )
    # Только один entry; при повторном вызове record вернул существующую запись.
    assert entries.count() == 1
    assert entries.first().amount == Decimal("100")  # значение исходного вызова
