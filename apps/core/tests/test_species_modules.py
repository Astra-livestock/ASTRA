"""
Видовые модули (МРС, КРС молочный и мясной, лошади) — .full-review T-L1.

Модели видовых событий проверяются одним набором правил, общим для всех
событий: запись создаётся, неизменяема, не удаляется, ведёт историю и не
может ссылаться на животное другого хозяйства.
"""
from datetime import date
from decimal import Decimal

import pytest
from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import models

from apps.accounts.tests.factories import UserFactory
from apps.core.models import BaseEvent
from apps.core.tests.factories import AnimalFactory

SPECIES_APPS = ("species_mrs", "species_cattle_dairy", "species_cattle_beef", "species_equine")

EVENT_MODELS = [
    m for label in SPECIES_APPS for m in apps.get_app_config(label).get_models()
    if issubclass(m, BaseEvent)
]


def _value_for(field):
    """Минимальное допустимое значение обязательного поля."""
    if field.choices:
        return field.choices[0][0]
    if isinstance(field, models.DecimalField):
        return Decimal("1.0")
    if isinstance(field, models.FloatField):
        return 1.0
    if isinstance(field, models.IntegerField):  # включая Positive*/Small*
        return 1
    if isinstance(field, models.BooleanField):
        return False
    if isinstance(field, models.DateTimeField):
        from django.utils import timezone

        return timezone.now()
    if isinstance(field, models.DateField):
        return date(2026, 1, 15)
    if isinstance(field, models.CharField | models.TextField):
        return "1"
    raise NotImplementedError(f"{field.model.__name__}.{field.name}: {type(field).__name__}")


def _build(model, animal, user, **extra):
    base = {"animal": animal, "tenant": animal.tenant, "recorded_by": user, "event_date": date(2026, 1, 15)}
    for field in model._meta.concrete_fields:
        if (field.name in base or field.primary_key or field.null or field.has_default()
                or getattr(field, "auto_now_add", False) or field.is_relation):
            continue
        base[field.name] = _value_for(field)
    base.update(extra)
    return model(**base)


def test_all_species_apps_have_event_models():
    found = {m._meta.app_label for m in EVENT_MODELS}
    assert found == set(SPECIES_APPS)


@pytest.mark.django_db
@pytest.mark.parametrize("model", EVENT_MODELS, ids=lambda m: f"{m._meta.app_label}.{m.__name__}")
class TestSpeciesEvent:
    def test_create_immutable_and_history(self, model):
        user = UserFactory(role="admin")
        animal = AnimalFactory(tenant=user.tenant)
        event = _build(model, animal, user)
        event.full_clean()
        event.save()
        assert model.objects.filter(pk=event.pk, tenant=user.tenant).exists()
        assert event.is_effective
        assert event.history.count() == 1
        with pytest.raises(ValueError, match="immutable"):
            event.save()
        with pytest.raises(ValueError):
            event.delete()

    def test_foreign_tenant_animal_rejected(self, model):
        user = UserFactory(role="admin")
        foreign_animal = AnimalFactory()
        event = _build(model, foreign_animal, user, tenant=user.tenant)
        with pytest.raises(ValidationError):
            event.save()
        assert not model.objects.exists()

    def test_foreign_tenant_relations_rejected(self, model):
        """Прочие связи с хозяйством (партнёр, мать и т.п.) — тоже только своё хозяйство."""
        relations = [f for f in model._meta.concrete_fields
                     if f.is_relation and f.related_model.__name__ == "Animal" and f.name != "animal"]
        if not relations:
            pytest.skip("нет дополнительных связей с животными")
        user = UserFactory(role="admin")
        animal = AnimalFactory(tenant=user.tenant)
        foreign = AnimalFactory()
        for field in relations:
            event = _build(model, animal, user, **{field.name: foreign})
            with pytest.raises(ValidationError):
                event.save()
