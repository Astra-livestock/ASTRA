"""
Сервисы ядра: EffectiveStateService, transfer, weight update.
"""
from decimal import Decimal

from django.db import transaction

from apps.accounts.services import log_action

from .models import Animal, AnimalGroupHistory


class EffectiveStateService:
    """
    Вычисляет актуальное состояние животного из event chain.
    Вызывается при: создании события, коррекции, отмене.
    """

    @staticmethod
    @transaction.atomic
    def recalculate_animal(animal):
        from apps.events.models import CullingDecision, TransferRecord, WeighingRecord

        # Базовый фильтр: effective + не cancel/correction (только "реальные" события)
        effective_q = {"animal": animal, "is_effective": True, "cancels__isnull": True}

        # last_weight: последний effective WeighingRecord по event_date
        effective_weight = WeighingRecord.objects.filter(
            **effective_q,
        ).order_by("-event_date", "-created_at").first()
        animal.last_weight = effective_weight.weight if effective_weight else None

        # current_group: последний effective TransferRecord по event_date
        effective_transfer = TransferRecord.objects.filter(
            **effective_q,
        ).order_by("-event_date", "-created_at").first()
        if effective_transfer:
            animal.current_group = effective_transfer.to_group

        # status: проверить effective CullingDecision
        effective_culling = CullingDecision.objects.filter(
            **effective_q,
        ).order_by("-event_date", "-created_at").first()
        if effective_culling:
            animal.status = "culled"
        elif animal.status == "culled":
            animal.status = "active"

        animal.save(update_fields=["last_weight", "current_group", "status", "updated_at"])

    @staticmethod
    def ensure_group_history(transfer):
        """Создать запись AnimalGroupHistory при TransferRecord."""
        if not transfer.is_effective:
            return

        AnimalGroupHistory.objects.create(
            animal=transfer.animal,
            from_group=transfer.from_group,
            to_group=transfer.to_group,
            moved_by=transfer.recorded_by,
            tenant=transfer.tenant,
        )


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
    """Пометить событие как неактуальное при коррекции (через queryset.update)."""
    type(event).objects.filter(pk=event.pk).update(
        is_effective=False,
        superseded_by=correcting_event,
    )


def mark_cancelled(event, cancelling_event):
    """Пометить событие как отменённое (через queryset.update)."""
    type(event).objects.filter(pk=event.pk).update(
        is_effective=False,
    )
