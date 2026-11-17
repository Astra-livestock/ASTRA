"""
Тесты: immutability событий.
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
        with pytest.raises(ValueError, match="immutable|изменять"):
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
        with pytest.raises(ValueError, match="immutable|изменять"):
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

    def test_only_service_fields_change_outside_save(self):
        """
        Обход save() (bulk_update/update) допустим только для служебных полей
        цепочки в apps/core/services.mark_corrected; данные события (вес, дата,
        животное) после создания не меняются ни одним путём кода.
        """
        import ast
        from pathlib import Path

        from django.conf import settings

        allowed = {"is_effective", "superseded_by"}
        event_models = {"WeighingRecord", "TransferRecord", "CullingDecision", "VeterinaryAction",
                        "ReproductionEvent", "ShearingRecord", "BoniteringResult", "MilkRecord",
                        "InseminationRecord", "FeedingRecord", "HoofCareRecord", "TrainingRecord"}
        violations = []
        for path in Path(settings.BASE_DIR, "apps").rglob("*.py"):
            if "tests" in path.parts or "migrations" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                name = getattr(func, "id", None) or getattr(func, "attr", None)
                if name == "bulk_update_with_history" and len(node.args) >= 3:
                    fields = {e.value for e in getattr(node.args[2], "elts", []) if isinstance(e, ast.Constant)}
                    if not fields <= allowed:
                        violations.append(f"{path.name}:{node.lineno} {fields - allowed}")
                if name == "update" and isinstance(func, ast.Attribute):
                    src = ast.unparse(func.value)
                    if any(src.startswith(m + ".objects") for m in event_models):
                        fields = {k.arg for k in node.keywords}
                        if not fields <= allowed:
                            violations.append(f"{path.name}:{node.lineno} {fields - allowed}")
        assert violations == []

    def test_mark_corrected_changes_only_chain_fields(self):
        from apps.core.services import mark_corrected

        original = self._make_weighing()
        correction = WeighingRecord.objects.create(
            animal=original.animal, event_date=original.event_date, weight=46,
            tenant=original.tenant, recorded_by=original.recorded_by, correction_of=original,
        )
        mark_corrected(original, correction)
        original.refresh_from_db()
        assert (original.is_effective, original.superseded_by_id, float(original.weight)) == (
            False, correction.pk, 45.0)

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
        with pytest.raises(ValueError, match="immutable|изменять"):
            h.save()

    def test_history_delete_raises(self):
        from apps.core.models import AnimalGroupHistory
        h = AnimalGroupHistory.objects.create(
            animal=self.animal,
            to_group=self.group,
            moved_by=self.user,
            tenant=self.tenant,
        )
        with pytest.raises(ValueError, match="immutable|изменять"):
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
        with pytest.raises(ValueError, match="immutable|изменять"):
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
