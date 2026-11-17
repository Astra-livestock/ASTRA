"""
Сигналы для автоматического создания Outbox-событий (docs/INTEGRATION_VETIS.md).

При создании события учёта (WeighingRecord, TransferRecord, …) в той же
транзакции создаётся OutboxEvent для отправки в ВетИС (Хорриот).

Гарантии:
  * событие учёта НЕ сохраняется без записи в outbox: ошибка БД при создании
    outbox-записи пробрасывается и откатывает всю операцию — пользователь
    видит ошибку, а не тихую потерю синхронизации;
  * ошибка маппера (неполные данные) не блокирует учёт, но фиксируется
    outbox-записью в статусе DEAD_LETTER с текстом ошибки — её видно в
    админке и в уведомлении администратору;
  * коррекция/отмена не уходит в ВетИС как новое «*.created»:
      - исходное ещё не отправлено → его заявка обновляется (коррекция)
        или закрывается как CANCELLED (отмена);
      - исходное уже передано в ВетИС → создаётся событие «*.corrected» /
        «*.cancelled» в статусе MANUAL: изменение вносится оператором.
"""

import structlog
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from django.utils.translation import gettext

from .mappers import (
    map_animal_to_herriot,
    map_culling_to_herriot,
    map_identifier_to_herriot,
    map_transfer_to_herriot,
    map_vet_action_to_herriot,
    map_weighing_to_herriot,
)

logger = structlog.get_logger(__name__)


def _dump(payload_obj) -> dict:
    return payload_obj.model_dump(mode="json", exclude_none=False)


def _create(tenant, event_type, payload, *, entity_type, entity_id, status=None, error=""):
    from .models import OutboxEvent
    from .services import create_outbox_event

    event = create_outbox_event(
        tenant=tenant, event_type=event_type, payload=payload,
        entity_type=entity_type, entity_id=entity_id,
    )
    if status is not None:
        event.status = status
        event.error = error
        event.save(update_fields=["status", "error", "updated_at"])
        if status == OutboxEvent.EventStatus.DEAD_LETTER:
            logger.error(
                "outbox_event_dead_on_create", event_id=str(event.id), event_type=event_type,
                tenant_id=str(tenant.pk), entity_type=entity_type, entity_id=str(entity_id), error=error,
                exc_info=True,
            )
    return event


def _map_or_dead_letter(instance, mapper, event_type, entity_type):
    """Payload через маппер; при ошибке данных — DEAD_LETTER-запись, None."""
    from .models import OutboxEvent

    try:
        return _dump(mapper(instance))
    except Exception as exc:
        _create(
            instance.tenant, event_type,
            {"mapper_error": f"{type(exc).__name__}: {exc}", "entity_id": str(instance.pk)},
            entity_type=entity_type, entity_id=instance.pk,
            status=OutboxEvent.EventStatus.DEAD_LETTER,
            error=gettext("Не удалось сформировать данные для ВетИС: {error}").format(
                error=f"{type(exc).__name__}: {exc}"),
        )
        return None


def _handle_chain_event(instance, *, base, entity_type, mapper) -> None:
    """Коррекция (correction_of) или отмена (cancels) уже существующего события."""
    from .models import OutboxEvent

    is_cancel = bool(getattr(instance, "cancels_id", None))
    original_id = instance.cancels_id if is_cancel else instance.correction_of_id
    original_outbox = (
        OutboxEvent.objects.filter(entity_type=entity_type, entity_id=original_id)
        .order_by("-created_at").first()
    )
    not_sent_yet = (OutboxEvent.EventStatus.PENDING, OutboxEvent.EventStatus.FAILED)

    if original_outbox is not None and original_outbox.status in not_sent_yet:
        if is_cancel:
            original_outbox.status = OutboxEvent.EventStatus.CANCELLED
            original_outbox.error = gettext("Событие учёта отменено ({id}) до отправки в ВетИС.").format(
                id=instance.pk)
            original_outbox.next_retry_at = None
            original_outbox.save(update_fields=["status", "error", "next_retry_at", "updated_at"])
            return
        payload = _map_or_dead_letter(instance, mapper, f"{base}.created", entity_type)
        if payload is not None:
            # В ВетИС уйдут уже исправленные данные
            original_outbox.payload = payload
            original_outbox.entity_id = instance.pk
            original_outbox.save(update_fields=["payload", "entity_id", "updated_at"])
        return

    if original_outbox is None:
        if not is_cancel:
            # Исходное в outbox не попадало — отправляем исправленное как новое
            payload = _map_or_dead_letter(instance, mapper, f"{base}.created", entity_type)
            if payload is not None:
                _create(instance.tenant, f"{base}.created", payload, entity_type=entity_type, entity_id=instance.pk)
        return

    kind = "cancelled" if is_cancel else "corrected"
    try:
        data = _dump(mapper(instance))
    except Exception as exc:
        data = {"mapper_error": f"{type(exc).__name__}: {exc}"}
    _create(
        instance.tenant, f"{base}.{kind}",
        {
            "original_event_id": str(original_id),
            "original_outbox_id": str(original_outbox.pk),
            "original_application_id": original_outbox.application_id,
            "reason_code": getattr(instance, "reason_code", ""),
            "correction_note": getattr(instance, "correction_note", ""),
            "data": data,
        },
        entity_type=entity_type, entity_id=instance.pk,
        status=OutboxEvent.EventStatus.MANUAL,
        error=(
            gettext("Исходное событие уже передано в ВетИС (статус «{status}»). Отмену нужно внести "
                    "в ВетИС вручную, затем закрыть событие.")
            if is_cancel else
            gettext("Исходное событие уже передано в ВетИС (статус «{status}»). Исправление нужно внести "
                    "в ВетИС вручную, затем закрыть событие.")
        ).format(status=original_outbox.get_status_display()),
    )


def _on_created(instance, *, base, entity_type, mapper):
    if getattr(instance, "correction_of_id", None) or getattr(instance, "cancels_id", None):
        _handle_chain_event(instance, base=base, entity_type=entity_type, mapper=mapper)
        return
    payload = _map_or_dead_letter(instance, mapper, f"{base}.created", entity_type)
    if payload is not None:
        _create(instance.tenant, f"{base}.created", payload, entity_type=entity_type, entity_id=instance.pk)


@receiver(post_save, sender="events.WeighingRecord")
def on_weighing_created(sender, instance, created, **kwargs):
    if created:
        _on_created(instance, base="weighing", entity_type="weighing", mapper=map_weighing_to_herriot)


@receiver(post_save, sender="events.TransferRecord")
def on_transfer_created(sender, instance, created, **kwargs):
    if created:
        _on_created(instance, base="transfer", entity_type="transfer", mapper=map_transfer_to_herriot)


@receiver(post_save, sender="events.CullingDecision")
def on_culling_created(sender, instance, created, **kwargs):
    if created:
        _on_created(instance, base="culling", entity_type="culling", mapper=map_culling_to_herriot)


@receiver(post_save, sender="veterinary.VeterinaryAction")
def on_vet_action_created(sender, instance, created, **kwargs):
    if created:
        _on_created(instance, base="vet_action", entity_type="vet_event", mapper=map_vet_action_to_herriot)


@receiver(post_save, sender="core.AnimalIdentifier")
def on_identifier_created(sender, instance, created, **kwargs):
    if created:
        _on_created(instance, base="identifier", entity_type="identifier", mapper=map_identifier_to_herriot)


# Поля карточки, изменение которых должно попасть в ВетИС
ANIMAL_TRACKED_FIELDS = ("name", "sex", "date_of_birth", "breed_id", "species_id")
# Что умеет операция ModifyAnimalRegistration (operations/herriot.py)
ANIMAL_AUTO_UPDATABLE = {"name"}


@receiver(pre_save, sender="core.Animal")
def remember_animal_state(sender, instance, **kwargs):
    if instance.pk and not instance._state.adding:
        instance._vetis_before = (
            sender.objects.filter(pk=instance.pk).values(*ANIMAL_TRACKED_FIELDS).first() or {}
        )


def _vetis_ref(entity_type, entity_id):
    from .models import VetisEntityRef

    return VetisEntityRef.objects.filter(local_entity_type=entity_type, local_entity_id=entity_id).first()


@receiver(post_save, sender="core.Animal")
def on_animal_created(sender, instance, created, **kwargs):
    """Animal: регистрация в Хорриот при создании; изменения карточки — после регистрации."""
    if created:
        _on_created(instance, base="animal", entity_type="animal", mapper=map_animal_to_herriot)
        return
    before = getattr(instance, "_vetis_before", None)
    if not before:
        return
    changed = {f for f in ANIMAL_TRACKED_FIELDS if before.get(f) != getattr(instance, f)}
    ref = _vetis_ref("animal", instance.pk) if changed else None
    if not changed or ref is None:
        return  # не изменилось или животное ещё не зарегистрировано в ВетИС
    from .models import OutboxEvent

    payload = {**_dump(map_animal_to_herriot(instance)), "record_uuid": ref.record_uuid,
               "changed_fields": sorted(changed)}
    if changed <= ANIMAL_AUTO_UPDATABLE:
        _create(instance.tenant, "animal.updated", payload, entity_type="animal", entity_id=instance.pk)
    else:
        labels = ", ".join(sorted(changed - ANIMAL_AUTO_UPDATABLE))
        _create(
            instance.tenant, "animal.updated", payload, entity_type="animal", entity_id=instance.pk,
            status=OutboxEvent.EventStatus.MANUAL,
            error=gettext("Изменены поля ({fields}), которые ВетИС не позволяет менять заявкой — "
                          "внесите изменения вручную.").format(fields=labels),
        )


@receiver(post_save, sender="core.AnimalIdentifier")
def on_identifier_removed(sender, instance, created, update_fields=None, **kwargs):
    """Снятие зарегистрированного в ВетИС идентификатора — задача оператору."""
    if created or instance.is_active or (update_fields and "is_active" not in update_fields):
        return
    ref = _vetis_ref("identifier", instance.pk)
    if ref is None:
        return
    from .models import OutboxEvent

    _create(
        instance.tenant, "identifier.removed",
        {"identifier_id": str(instance.pk), "value": instance.value, "entity_guid": ref.entity_guid,
         "removed_at": str(instance.removed_at or "")},
        entity_type="identifier", entity_id=instance.pk,
        status=OutboxEvent.EventStatus.MANUAL,
        error=gettext("Идентификатор снят в АСТРА — отметьте снятие средства маркирования в Хорриот вручную."),
    )
