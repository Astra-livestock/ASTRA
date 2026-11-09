"""
Сигналы для автоматического создания Outbox-событий (§3.4).

При создании события (WeighingRecord, TransferRecord, и т.д.)
автоматически создаётся OutboxEvent для отправки в Хорриот.

Payload строится через apps.integration.mappers — это гарантирует:
- валидацию структуры (Pydantic) ДО постановки в очередь;
- единый источник истины для контракта с внешней системой;
- юнит-тестируемость преобразования.
"""

import structlog
from django.db.models.signals import post_save
from django.dispatch import receiver

from .mappers import (
    map_animal_to_herriot,
    map_culling_to_herriot,
    map_identifier_to_herriot,
    map_transfer_to_herriot,
    map_vet_action_to_herriot,
    map_weighing_to_herriot,
)

logger = structlog.get_logger(__name__)


def _safe_create_outbox(tenant, event_type: str, payload_obj, *, entity_type: str = "", entity_id=None):
    """
    Создать outbox-событие через mapper-payload.

    payload_obj — Pydantic-модель из apps.integration.mappers.
    Если валидация не прошла или БД-операция упала — логируем,
    но НЕ ломаем основной flow создания доменного события.
    """
    try:
        from .services import create_outbox_event
        # Pydantic уже валидировал поля при создании; .model_dump() даст dict.
        payload = payload_obj.model_dump(mode="json", exclude_none=False)
        # entity_type/entity_id связывают outbox-событие с локальной сущностью:
        # по ним SyncLog показывается в карточке животного, а on_complete
        # сохраняет VetisEntityRef для reconciliation.
        create_outbox_event(
            tenant=tenant, event_type=event_type, payload=payload,
            entity_type=entity_type, entity_id=entity_id,
        )
    except Exception as exc:
        logger.error(
            "outbox_signal_failed",
            event_type=event_type,
            error=str(exc),
            error_type=type(exc).__name__,
        )


@receiver(post_save, sender="events.WeighingRecord")
def on_weighing_created(sender, instance, created, **kwargs):
    if not created:
        return
    try:
        payload = map_weighing_to_herriot(instance)
    except Exception as exc:
        logger.error("herriot_mapper_weighing_failed", error=str(exc), event_id=str(instance.id))
        return
    _safe_create_outbox(instance.tenant, "weighing.created", payload, entity_type="weighing", entity_id=instance.id)


@receiver(post_save, sender="events.TransferRecord")
def on_transfer_created(sender, instance, created, **kwargs):
    if not created:
        return
    try:
        payload = map_transfer_to_herriot(instance)
    except Exception as exc:
        logger.error("herriot_mapper_transfer_failed", error=str(exc), event_id=str(instance.id))
        return
    _safe_create_outbox(instance.tenant, "transfer.created", payload, entity_type="transfer", entity_id=instance.id)


@receiver(post_save, sender="events.CullingDecision")
def on_culling_created(sender, instance, created, **kwargs):
    if not created:
        return
    try:
        payload = map_culling_to_herriot(instance)
    except Exception as exc:
        logger.error("herriot_mapper_culling_failed", error=str(exc), event_id=str(instance.id))
        return
    _safe_create_outbox(instance.tenant, "culling.created", payload, entity_type="culling", entity_id=instance.id)


@receiver(post_save, sender="veterinary.VeterinaryAction")
def on_vet_action_created(sender, instance, created, **kwargs):
    if not created:
        return
    try:
        payload = map_vet_action_to_herriot(instance)
    except Exception as exc:
        logger.error("herriot_mapper_vet_failed", error=str(exc), event_id=str(instance.id))
        return
    _safe_create_outbox(instance.tenant, "vet_action.created", payload, entity_type="vet_event", entity_id=instance.id)


@receiver(post_save, sender="core.AnimalIdentifier")
def on_identifier_created(sender, instance, created, **kwargs):
    if not created:
        return
    try:
        payload = map_identifier_to_herriot(instance)
    except Exception as exc:
        logger.error("herriot_mapper_identifier_failed", error=str(exc), identifier_id=str(instance.id))
        return
    _safe_create_outbox(instance.tenant, "identifier.created", payload, entity_type="identifier", entity_id=instance.id)


@receiver(post_save, sender="core.Animal")
def on_animal_created(sender, instance, created, **kwargs):
    """
    Animal.created → Outbox → Хорриот.

    Dispatcher в HerriotAdapter.send_event() ожидает 'animal.created'.
    Без этого сигнала новые животные не синхронизируются во ВетИС.
    """
    if not created:
        return
    try:
        payload = map_animal_to_herriot(instance)
    except Exception as exc:
        logger.error("herriot_mapper_animal_failed", error=str(exc), animal_id=str(instance.id))
        return
    _safe_create_outbox(instance.tenant, "animal.created", payload, entity_type="animal", entity_id=instance.id)
