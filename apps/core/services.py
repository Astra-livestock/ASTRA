from django.utils import timezone

from apps.accounts.services import log_action

from .models import Animal, AnimalGroupHistory


def transfer_animal(animal: Animal, to_group, user, event_date=None):
    """
    Переместить животное в другую группу.
    Создаёт AnimalGroupHistory и обновляет Animal.current_group.
    """
    from_group = animal.current_group

    AnimalGroupHistory.objects.create(
        animal=animal,
        from_group=from_group,
        to_group=to_group,
        moved_by=user,
        tenant=animal.tenant,
    )

    animal.current_group = to_group
    animal.save(update_fields=["current_group", "updated_at"])

    log_action(
        user=user,
        action="animal_transferred",
        object_type="Animal",
        object_id=animal.id,
        metadata={"from_group": str(from_group) if from_group else None, "to_group": str(to_group)},
    )

    return animal


def update_animal_weight(animal: Animal, weight):
    """Обновить денормализованный last_weight после взвешивания."""
    animal.last_weight = weight
    animal.save(update_fields=["last_weight", "updated_at"])


def mark_corrected(event, correcting_event):
    """Пометить событие как неактуальное при коррекции."""
    event.is_effective = False
    event.save(update_fields=["is_effective"])


def mark_cancelled(event, cancelling_event):
    """Пометить событие как отменённое."""
    event.is_effective = False
    event.save(update_fields=["is_effective"])
