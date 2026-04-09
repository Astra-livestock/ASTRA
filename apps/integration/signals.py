"""
Сигналы для автоматического создания Outbox-событий (§3.4).
При создании события (WeighingRecord, TransferRecord, и т.д.)
автоматически создаётся OutboxEvent для отправки в Хорриот.
"""

import structlog
from django.db.models.signals import post_save
from django.dispatch import receiver

logger = structlog.get_logger(__name__)


def _safe_create_outbox(tenant, event_type: str, payload: dict):
    """Создать outbox-событие, не ломая основной flow при ошибке."""
    try:
        from .services import create_outbox_event
        create_outbox_event(tenant=tenant, event_type=event_type, payload=payload)
    except Exception as e:
        logger.error("outbox_signal_failed", event_type=event_type, error=str(e))


@receiver(post_save, sender="events.WeighingRecord")
def on_weighing_created(sender, instance, created, **kwargs):
    if not created:
        return
    _safe_create_outbox(
        tenant=instance.tenant,
        event_type="weighing.created",
        payload={
            "animal_id": str(instance.animal_id),
            "animal_inv": getattr(instance.animal, "inventory_number", ""),
            "weight": str(instance.weight),
            "event_date": str(instance.event_date),
            "event_id": str(instance.id),
        },
    )


@receiver(post_save, sender="events.TransferRecord")
def on_transfer_created(sender, instance, created, **kwargs):
    if not created:
        return
    _safe_create_outbox(
        tenant=instance.tenant,
        event_type="transfer.created",
        payload={
            "animal_id": str(instance.animal_id),
            "animal_inv": getattr(instance.animal, "inventory_number", ""),
            "from_group_id": str(instance.from_group_id) if instance.from_group_id else None,
            "to_group_id": str(instance.to_group_id),
            "event_date": str(instance.event_date),
            "event_id": str(instance.id),
        },
    )


@receiver(post_save, sender="events.CullingDecision")
def on_culling_created(sender, instance, created, **kwargs):
    if not created:
        return
    _safe_create_outbox(
        tenant=instance.tenant,
        event_type="culling.created",
        payload={
            "animal_id": str(instance.animal_id),
            "animal_inv": getattr(instance.animal, "inventory_number", ""),
            "reason": instance.reason,
            "event_date": str(instance.event_date),
            "event_id": str(instance.id),
        },
    )


@receiver(post_save, sender="veterinary.VeterinaryAction")
def on_vet_action_created(sender, instance, created, **kwargs):
    if not created:
        return
    _safe_create_outbox(
        tenant=instance.tenant,
        event_type="vet_action.created",
        payload={
            "animal_id": str(instance.animal_id),
            "animal_inv": getattr(instance.animal, "inventory_number", ""),
            "action_type": instance.action_type,
            "event_date": str(instance.event_date),
            "event_id": str(instance.id),
            "drug_id": str(instance.drug_id) if instance.drug_id else None,
            "dose": instance.dose,
        },
    )


@receiver(post_save, sender="core.AnimalIdentifier")
def on_identifier_created(sender, instance, created, **kwargs):
    if not created:
        return
    _safe_create_outbox(
        tenant=instance.tenant,
        event_type="identifier.created",
        payload={
            "animal_id": str(instance.animal_id),
            "identifier_type": instance.identifier_type,
            "value": instance.value,
            "applied_at": str(instance.applied_at),
            "identifier_id": str(instance.id),
        },
    )
