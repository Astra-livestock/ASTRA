"""
P0 тесты: immutability событий (§4.2).
BaseEvent.save() запрещает update, BaseEvent.delete() запрещает удаление.
AnimalGroupHistory тоже immutable.
"""

from datetime import date

import pytest

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.tests.factories import AnimalFactory, HousingGroupFactory
from apps.events.models import CullingDecision, TransferRecord, WeighingRecord


@pytest.mark.django_db
class TestEventImmutability:
    """BaseEvent.save() / delete() enforcement."""

    def setup_method(self):
        self.tenant = TenantFactory()
        self.user = UserFactory(tenant=self.tenant, role="vet")
        self.animal = AnimalFactory(tenant=self.tenant)

    def _make_weighing(self, **kwargs):
        defaults = {
            "animal": self.animal,
            "event_date": date(2025, 3, 1),
            "weight": 45.0,
            "recorded_by": self.user,
            "tenant": self.tenant,
        }
        defaults.update(kwargs)
        return WeighingRecord.objects.create(**defaults)

    def test_weighing_save_on_existing_raises(self):
        w = self._make_weighing()
        w.comment = "попытка обновления"
        with pytest.raises(ValueError, match="immutable"):
            w.save()

    def test_weighing_delete_raises(self):
        w = self._make_weighing()
        with pytest.raises(ValueError, match="Удаление"):
            w.delete()

    def test_transfer_save_on_existing_raises(self):
        group = HousingGroupFactory(tenant=self.tenant, species=self.animal.species)
        t = TransferRecord.objects.create(
            animal=self.animal,
            event_date=date(2025, 3, 2),
            to_group=group,
            recorded_by=self.user,
            tenant=self.tenant,
        )
        t.comment = "edit"
        with pytest.raises(ValueError, match="immutable"):
            t.save()

    def test_transfer_delete_raises(self):
        group = HousingGroupFactory(tenant=self.tenant, species=self.animal.species)
        t = TransferRecord.objects.create(
            animal=self.animal,
            event_date=date(2025, 3, 2),
            to_group=group,
            recorded_by=self.user,
            tenant=self.tenant,
        )
        with pytest.raises(ValueError, match="Удаление"):
            t.delete()

    def test_culling_delete_raises(self):
        c = CullingDecision.objects.create(
            animal=self.animal,
            event_date=date(2025, 4, 1),
            reason="age",
            recorded_by=self.user,
            tenant=self.tenant,
        )
        with pytest.raises(ValueError, match="Удаление"):
            c.delete()

    def test_queryset_update_bypasses_immutability(self):
        """queryset.update() обходит save() — это легитимный путь для correction."""
        w = self._make_weighing()
        WeighingRecord.objects.filter(pk=w.pk).update(is_effective=False)
        w.refresh_from_db()
        assert w.is_effective is False

    def test_create_is_allowed(self):
        """Первичное создание НЕ блокируется."""
        w = self._make_weighing()
        assert w.pk is not None
        assert w.weight == 45.0


@pytest.mark.django_db
class TestAnimalGroupHistoryImmutability:
    """AnimalGroupHistory.save() / delete() enforcement."""

    def setup_method(self):
        self.tenant = TenantFactory()
        self.user = UserFactory(tenant=self.tenant)
        self.animal = AnimalFactory(tenant=self.tenant)
        self.group = HousingGroupFactory(tenant=self.tenant, species=self.animal.species)

    def test_history_update_raises(self):
        from apps.core.models import AnimalGroupHistory
        h = AnimalGroupHistory.objects.create(
            animal=self.animal,
            to_group=self.group,
            moved_by=self.user,
            tenant=self.tenant,
        )
        h.moved_by = None
        with pytest.raises(ValueError, match="immutable"):
            h.save()

    def test_history_delete_raises(self):
        from apps.core.models import AnimalGroupHistory
        h = AnimalGroupHistory.objects.create(
            animal=self.animal,
            to_group=self.group,
            moved_by=self.user,
            tenant=self.tenant,
        )
        with pytest.raises(ValueError, match="immutable"):
            h.delete()


@pytest.mark.django_db
class TestVetActionImmutability:

    def setup_method(self):
        self.tenant = TenantFactory()
        self.user = UserFactory(tenant=self.tenant, role="vet")
        self.animal = AnimalFactory(tenant=self.tenant)

    def test_vet_action_update_raises(self):
        from apps.veterinary.models import VeterinaryAction
        va = VeterinaryAction.objects.create(
            animal=self.animal,
            event_date=date(2025, 3, 10),
            action_type="vaccination",
            recorded_by=self.user,
            tenant=self.tenant,
        )
        va.diagnosis = "edit"
        with pytest.raises(ValueError, match="immutable"):
            va.save()

    def test_vet_action_delete_raises(self):
        from apps.veterinary.models import VeterinaryAction
        va = VeterinaryAction.objects.create(
            animal=self.animal,
            event_date=date(2025, 3, 10),
            action_type="vaccination",
            recorded_by=self.user,
            tenant=self.tenant,
        )
        with pytest.raises(ValueError, match="Удаление"):
            va.delete()
