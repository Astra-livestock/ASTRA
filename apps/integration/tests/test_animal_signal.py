"""
Тесты для post_save(Animal) → Outbox (v4.5 §3.4, §6.1).
Закрывает ранее отсутствующую ветку: HerriotAdapter ждал 'animal.created',
но никакой сигнал её не создавал.
"""
import pytest

from apps.core.tests.factories import AnimalFactory
from apps.integration.models import OutboxEvent


@pytest.mark.django_db
class TestAnimalCreatedSignal:
    def test_outbox_created_on_new_animal(self):
        animal = AnimalFactory()
        events = OutboxEvent.objects.filter(
            tenant=animal.tenant, event_type="animal.created",
        )
        assert events.count() == 1

        payload = events.first().payload
        assert payload["animal_id"] == str(animal.id)
        assert payload["inventory_number"] == animal.inventory_number
        assert payload["sex"] == animal.sex

    def test_no_outbox_on_animal_update(self):
        animal = AnimalFactory()
        OutboxEvent.objects.filter(tenant=animal.tenant).delete()

        animal.name = "Новое имя"
        animal.save()

        assert not OutboxEvent.objects.filter(
            tenant=animal.tenant, event_type="animal.created",
        ).exists()
