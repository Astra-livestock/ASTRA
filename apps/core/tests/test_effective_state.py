"""
P0 тесты: EffectiveStateService — пересчёт состояния из event chain (§4.2).
Проверяем: last_weight, current_group, status корректно вычисляются
из effective событий, а не из прямых обновлений.
"""

from datetime import date
from decimal import Decimal

import pytest

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.models import Animal
from apps.core.services import EffectiveStateService, mark_cancelled, mark_corrected
from apps.core.tests.factories import AnimalFactory, HousingGroupFactory
from apps.events.models import CullingDecision, TransferRecord, WeighingRecord


@pytest.mark.django_db
class TestRecalculateWeight:
    """last_weight пересчитывается из effective WeighingRecords."""

    def setup_method(self):
        self.tenant = TenantFactory()
        self.user = UserFactory(tenant=self.tenant, role="zootech")
        self.animal = AnimalFactory(tenant=self.tenant)

    def test_single_weighing(self):
        WeighingRecord.objects.create(
            animal=self.animal, event_date=date(2025, 1, 1),
            weight=Decimal("45.00"), recorded_by=self.user, tenant=self.tenant,
        )
        EffectiveStateService.recalculate_animal(self.animal)
        self.animal.refresh_from_db()
        assert self.animal.last_weight == Decimal("45.00")

    def test_latest_weighing_wins(self):
        WeighingRecord.objects.create(
            animal=self.animal, event_date=date(2025, 1, 1),
            weight=Decimal("40.00"), recorded_by=self.user, tenant=self.tenant,
        )
        WeighingRecord.objects.create(
            animal=self.animal, event_date=date(2025, 2, 1),
            weight=Decimal("50.00"), recorded_by=self.user, tenant=self.tenant,
        )
        EffectiveStateService.recalculate_animal(self.animal)
        self.animal.refresh_from_db()
        assert self.animal.last_weight == Decimal("50.00")

    def test_cancelled_weighing_excluded(self):
        w1 = WeighingRecord.objects.create(
            animal=self.animal, event_date=date(2025, 1, 1),
            weight=Decimal("40.00"), recorded_by=self.user, tenant=self.tenant,
        )
        w2 = WeighingRecord.objects.create(
            animal=self.animal, event_date=date(2025, 2, 1),
            weight=Decimal("99.00"), recorded_by=self.user, tenant=self.tenant,
        )
        # Отменяем w2 (ошибочный вес)
        cancel = WeighingRecord.objects.create(
            animal=self.animal, event_date=date(2025, 2, 1),
            weight=Decimal("99.00"), cancels=w2,
            recorded_by=self.user, tenant=self.tenant,
        )
        mark_cancelled(w2, cancel)

        EffectiveStateService.recalculate_animal(self.animal)
        self.animal.refresh_from_db()
        # Должен вернуть к w1
        assert self.animal.last_weight == Decimal("40.00")

    def test_corrected_weighing_uses_correction(self):
        w1 = WeighingRecord.objects.create(
            animal=self.animal, event_date=date(2025, 1, 1),
            weight=Decimal("40.00"), recorded_by=self.user, tenant=self.tenant,
        )
        # Коррекция: вес был 40, на самом деле 42
        w_corr = WeighingRecord.objects.create(
            animal=self.animal, event_date=date(2025, 1, 1),
            weight=Decimal("42.00"), correction_of=w1,
            recorded_by=self.user, tenant=self.tenant,
        )
        mark_corrected(w1, w_corr)

        EffectiveStateService.recalculate_animal(self.animal)
        self.animal.refresh_from_db()
        assert self.animal.last_weight == Decimal("42.00")

    def test_no_weighings_null_weight(self):
        self.animal.last_weight = Decimal("50.00")
        self.animal.save(update_fields=["last_weight"])

        EffectiveStateService.recalculate_animal(self.animal)
        self.animal.refresh_from_db()
        assert self.animal.last_weight is None


@pytest.mark.django_db
class TestRecalculateGroup:
    """current_group пересчитывается из effective TransferRecords."""

    def setup_method(self):
        self.tenant = TenantFactory()
        self.user = UserFactory(tenant=self.tenant, role="zootech")
        self.animal = AnimalFactory(tenant=self.tenant)
        self.group_a = HousingGroupFactory(tenant=self.tenant, species=self.animal.species)
        self.group_b = HousingGroupFactory(tenant=self.tenant, species=self.animal.species)

    def test_transfer_updates_group(self):
        TransferRecord.objects.create(
            animal=self.animal, event_date=date(2025, 1, 1),
            to_group=self.group_a, recorded_by=self.user, tenant=self.tenant,
        )
        EffectiveStateService.recalculate_animal(self.animal)
        self.animal.refresh_from_db()
        assert self.animal.current_group == self.group_a

    def test_latest_transfer_wins(self):
        TransferRecord.objects.create(
            animal=self.animal, event_date=date(2025, 1, 1),
            to_group=self.group_a, recorded_by=self.user, tenant=self.tenant,
        )
        TransferRecord.objects.create(
            animal=self.animal, event_date=date(2025, 2, 1),
            to_group=self.group_b, recorded_by=self.user, tenant=self.tenant,
        )
        EffectiveStateService.recalculate_animal(self.animal)
        self.animal.refresh_from_db()
        assert self.animal.current_group == self.group_b

    def test_cancelled_transfer_reverts(self):
        t1 = TransferRecord.objects.create(
            animal=self.animal, event_date=date(2025, 1, 1),
            to_group=self.group_a, recorded_by=self.user, tenant=self.tenant,
        )
        t2 = TransferRecord.objects.create(
            animal=self.animal, event_date=date(2025, 2, 1),
            to_group=self.group_b, recorded_by=self.user, tenant=self.tenant,
        )
        cancel = TransferRecord.objects.create(
            animal=self.animal, event_date=date(2025, 2, 1),
            to_group=self.group_b, cancels=t2,
            recorded_by=self.user, tenant=self.tenant,
        )
        mark_cancelled(t2, cancel)

        EffectiveStateService.recalculate_animal(self.animal)
        self.animal.refresh_from_db()
        assert self.animal.current_group == self.group_a


@pytest.mark.django_db
class TestRecalculateStatus:
    """status пересчитывается при CullingDecision."""

    def setup_method(self):
        self.tenant = TenantFactory()
        self.user = UserFactory(tenant=self.tenant, role="admin")
        self.animal = AnimalFactory(tenant=self.tenant, status="active")

    def test_culling_sets_culled(self):
        CullingDecision.objects.create(
            animal=self.animal, event_date=date(2025, 4, 1),
            reason="age", recorded_by=self.user, tenant=self.tenant,
        )
        EffectiveStateService.recalculate_animal(self.animal)
        self.animal.refresh_from_db()
        assert self.animal.status == "culled"

    def test_cancelled_culling_reverts_to_active(self):
        c = CullingDecision.objects.create(
            animal=self.animal, event_date=date(2025, 4, 1),
            reason="health", recorded_by=self.user, tenant=self.tenant,
        )
        # Отменяем
        cancel = CullingDecision.objects.create(
            animal=self.animal, event_date=date(2025, 4, 1),
            reason="health", cancels=c,
            recorded_by=self.user, tenant=self.tenant,
        )
        mark_cancelled(c, cancel)

        EffectiveStateService.recalculate_animal(self.animal)
        self.animal.refresh_from_db()
        assert self.animal.status == "active"

    def test_no_culling_keeps_active(self):
        EffectiveStateService.recalculate_animal(self.animal)
        self.animal.refresh_from_db()
        assert self.animal.status == "active"


@pytest.mark.django_db
class TestEnsureGroupHistory:
    """EffectiveStateService.ensure_group_history() создаёт AnimalGroupHistory."""

    def setup_method(self):
        self.tenant = TenantFactory()
        self.user = UserFactory(tenant=self.tenant)
        self.animal = AnimalFactory(tenant=self.tenant)
        self.group = HousingGroupFactory(tenant=self.tenant, species=self.animal.species)

    def test_creates_history_for_effective_transfer(self):
        from apps.core.models import AnimalGroupHistory
        transfer = TransferRecord.objects.create(
            animal=self.animal, event_date=date(2025, 1, 1),
            to_group=self.group, recorded_by=self.user, tenant=self.tenant,
        )
        EffectiveStateService.ensure_group_history(transfer)
        assert AnimalGroupHistory.objects.filter(animal=self.animal, to_group=self.group).exists()

    def test_skips_non_effective_transfer(self):
        from apps.core.models import AnimalGroupHistory
        transfer = TransferRecord.objects.create(
            animal=self.animal, event_date=date(2025, 1, 1),
            to_group=self.group, recorded_by=self.user, tenant=self.tenant,
        )
        TransferRecord.objects.filter(pk=transfer.pk).update(is_effective=False)
        transfer.refresh_from_db()
        EffectiveStateService.ensure_group_history(transfer)
        assert not AnimalGroupHistory.objects.filter(animal=self.animal).exists()
