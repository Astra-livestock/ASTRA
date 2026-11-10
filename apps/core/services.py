"""
Сервисы ядра: EffectiveStateService + correction/cancellation helpers.

Принцип: единственный источник истины для денормализованных полей Animal —
EffectiveStateService.recalculate_animal(). Прямая запись в Animal.last_weight,
Animal.current_group, Animal.status вне этого сервиса запрещена.
"""
from django.db import transaction

from .models import AnimalGroupHistory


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
        else:
            # Ни одного действующего перемещения (например, отменено
            # единственное) — возвращаем животное в исходную группу:
            # from_group самого раннего «первичного» перемещения.
            first_transfer = TransferRecord.objects.filter(
                animal=animal,
                cancels__isnull=True,
                correction_of__isnull=True,
            ).order_by("event_date", "created_at").first()
            if first_transfer:
                animal.current_group = first_transfer.from_group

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


def after_event_created(event, request=None):
    """
    Единый шаг после записи события учёта — и для REST API, и для web-форм
    (раньше web не писал аудит и иначе заполнял from_group — .full-review A-H4):
    пересчёт состояния животного, история перемещений, журнал аудита.
    """
    from apps.events.models import TransferRecord

    if event.is_effective:
        EffectiveStateService.recalculate_animal(event.animal)
        if isinstance(event, TransferRecord):
            EffectiveStateService.ensure_group_history(event)
    if request is not None:
        from apps.accounts.services import get_client_ip, log_action

        log_action(
            user=request.user,
            action=f"{type(event).__name__.lower()}_created",
            object_type=type(event).__name__,
            object_id=event.id,
            ip_address=get_client_ip(request),
            user_agent=request.META.get("HTTP_USER_AGENT", ""),
        )


# ---------------------------------------------------------------------------
# Correction / cancellation helpers (immutable bypass через queryset.update)
# ---------------------------------------------------------------------------

def mark_corrected(event, correcting_event):
    """
    Пометить событие как неактуальное при коррекции.
    Использует queryset.update() для bypass иммутабельности BaseEvent.save().
    """
    type(event).objects.filter(pk=event.pk).update(
        is_effective=False,
        superseded_by=correcting_event,
    )


def mark_cancelled(event, cancelling_event):
    """
    Пометить событие как отменённое.
    Симметрично mark_corrected: устанавливает superseded_by на cancel-событие
    для прозрачной трассировки в timeline и audit log.
    """
    type(event).objects.filter(pk=event.pk).update(
        is_effective=False,
        superseded_by=cancelling_event,
    )
