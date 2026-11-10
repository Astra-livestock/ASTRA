"""
Reconciliation — синхронизация изменений, инициированных НЕ нами.

Сценарий:
    Параллельно с нашим onboarding-фермером другой интегратор тоже может
    изменить карточку животного в Хорриот (ветстанция, районный ветврач).
    Чтобы не держать «протухшую» реплику, раз в час Celery вызывает
    GetAnimalRegistrationChangesList(periodBegin=last, periodEnd=now).
    Ответ — список изменений, которые мы применяем к VetisEntityRef и
    фиксируем в ReconciliationConflict, если у нас «своя» версия.

Флоу одной итерации:
    1. Взять/создать ReconciliationCheckpoint(tenant, entity_type).
    2. Вызвать client.get_changes(since=checkpoint.last_synced_at, until=now).
    3. Для каждой записи:
         - если нет VetisEntityRef — просто логируем (это новая сущность,
           созданная вне нашей системы — пока без автосоздания);
         - если record_uuid совпадает — noop;
         - если record_uuid расходится — обновляем ref + создаём
           ReconciliationConflict(status=OPEN).
    4. Двигаем checkpoint.last_synced_at = until.

Applier-callbacks отдельно для каждой entity_type, чтобы поддерживать
специфику (animal, vet_event, identifier).
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime

import structlog
from django.db import transaction
from django.utils import timezone as dj_tz

from apps.integration.models import (
    ReconciliationCheckpoint,
    ReconciliationConflict,
    SyncLog,
    VetisEntityRef,
)
from apps.integration.transport.base import ChangeRecord, VetisClient
from apps.integration.transport.factory import get_vetis_client

logger = structlog.get_logger(__name__)


# Маппинг entity_type → local_entity_type в VetisEntityRef.
# Пока идентичные, но явный маппинг упрощает расширение (например, когда
# remote enterprise ↔ local farm).
_ENTITY_TYPE_TO_LOCAL = {
    "animal": "animal",
    "vet_event": "vet_event",
    "identifier": "identifier",
}


@dataclass
class ReconciliationSummary:
    tenant_id: str
    entity_type: str
    fetched: int
    noop: int
    updated: int
    conflicts: int
    unknown: int
    window_begin: datetime | None
    window_end: datetime
    duration_ms: int
    failed: int = 0  # изменения, которые не удалось применить (окно не сдвигается)


def pull_changes(
    tenant,
    entity_type: str,
    *,
    client: VetisClient | None = None,
    now: datetime | None = None,
) -> ReconciliationSummary:
    """
    Одна итерация reconciliation для tenant × entity_type.

    Идемпотентна: если сервер вернул уже применённые изменения (равные
    record_uuid), то дополнительных транзакций не происходит.
    """
    if client is None:
        client = get_vetis_client()
    if now is None:
        now = dj_tz.now()

    started = time.monotonic()

    checkpoint, _ = ReconciliationCheckpoint.objects.get_or_create(
        tenant=tenant,
        entity_type=entity_type,
    )
    since = checkpoint.last_synced_at
    checkpoint.last_run_at = now

    try:
        changes = list(
            client.get_changes(entity_type=entity_type, since=since, until=now)
        )
    except Exception as exc:
        checkpoint.last_error = str(exc)[:2000]
        checkpoint.save(update_fields=["last_run_at", "last_error", "updated_at"])
        logger.error(
            "vetis_reconciliation_fetch_failed",
            tenant_id=str(tenant.id), entity_type=entity_type, error=str(exc),
            exc_info=True,
        )
        raise

    noop = updated = conflicts = unknown = 0
    local_entity_type = _ENTITY_TYPE_TO_LOCAL.get(entity_type, entity_type)

    failed = 0
    for change in changes:
        try:
            with transaction.atomic():
                result = _apply_change(tenant, local_entity_type, change)
        except Exception as exc:
            # сбой одной записи фиксируется в checkpoint, а не теряется (M4)
            failed += 1
            checkpoint.last_error = f"{type(exc).__name__}: {exc}"[:2000]
            logger.error("vetis_reconciliation_apply_failed", tenant_id=str(tenant.id),
                         entity_type=entity_type, error=str(exc), exc_info=True)
            continue
        if result == "noop":
            noop += 1
        elif result == "updated":
            updated += 1
        elif result == "conflict":
            conflicts += 1
        elif result == "unknown":
            unknown += 1
            logger.warning("vetis_reconciliation_unknown_entity", tenant_id=str(tenant.id), entity_type=entity_type)

    if failed:
        # окно не сдвигаем: несработавшие изменения будут получены повторно
        checkpoint.save(update_fields=["last_run_at", "last_error", "updated_at"])
        return ReconciliationSummary(
            tenant_id=str(tenant.id), entity_type=entity_type, fetched=len(changes),
            noop=noop, updated=updated, conflicts=conflicts, unknown=unknown,
            window_begin=since, window_end=now,
            duration_ms=int((time.monotonic() - started) * 1000), failed=failed,
        )
    checkpoint.last_synced_at = now
    checkpoint.last_success_at = now
    checkpoint.last_error = ""
    checkpoint.save(update_fields=[
        "last_run_at", "last_synced_at", "last_success_at", "last_error", "updated_at",
    ])

    duration_ms = int((time.monotonic() - started) * 1000)
    SyncLog.objects.create(
        tenant=tenant,
        direction=SyncLog.Direction.INBOUND,
        system="herriot",
        operation=f"GetChanges.{entity_type}",
        event_type=f"reconcile.{entity_type}",
        status="ok",
        duration_ms=duration_ms,
        request_xml=f"since={since}&until={now}",
        response_xml=(
            f"fetched={len(changes)} noop={noop} updated={updated} "
            f"conflicts={conflicts} unknown={unknown}"
        ),
    )
    logger.info(
        "vetis_reconciliation_completed",
        tenant_id=str(tenant.id), entity_type=entity_type,
        fetched=len(changes), noop=noop, updated=updated,
        conflicts=conflicts, unknown=unknown, duration_ms=duration_ms,
    )

    return ReconciliationSummary(
        tenant_id=str(tenant.id),
        entity_type=entity_type,
        fetched=len(changes),
        noop=noop,
        updated=updated,
        conflicts=conflicts,
        unknown=unknown,
        window_begin=since,
        window_end=now,
        duration_ms=duration_ms,
    )


def _apply_change(tenant, local_entity_type: str, change: ChangeRecord) -> str:
    """
    Обработка одной записи. Возвращает: noop | updated | conflict | unknown.

    Решение "conflict vs updated" зависит от наличия локальной «своей» версии:
    если наш record_uuid непуст и отличается от remote — это конфликт.
    Если наш record_uuid пуст (например, мы только что создали запись
    в ВетИС и ещё не дождались applicationResult) — просто обновляем.
    """
    # select_for_update() обязан выполняться внутри транзакции: в autocommit
    # (Celery-задача) Django бросает TransactionManagementError. Поэтому
    # блокировка и все изменения ref — в одном atomic-блоке.
    with transaction.atomic():
        try:
            # только своё хозяйство и свой тип сущности: изменения хозяйства A
            # не должны применяться к ссылкам хозяйства B (M-12)
            ref = VetisEntityRef.objects.select_for_update().get(
                service=VetisEntityRef.Service.HERRIOT,
                entity_guid=change.entity_guid,
                tenant=tenant,
                local_entity_type=local_entity_type,
            )
        except VetisEntityRef.DoesNotExist:
            logger.info(
                "vetis_reconciliation_unknown_entity",
                entity_guid=change.entity_guid, entity_type=local_entity_type,
            )
            return "unknown"

        if ref.record_uuid and ref.record_uuid == change.record_uuid:
            return "noop"

        local_uuid_before = ref.record_uuid
        if local_uuid_before and local_uuid_before != change.record_uuid:
            ReconciliationConflict.objects.create(
                tenant=ref.tenant,
                entity_type=local_entity_type,
                entity_guid=change.entity_guid,
                local_record_uuid=local_uuid_before,
                remote_record_uuid=change.record_uuid,
                remote_payload=change.payload,
            )
            result = "conflict"
        else:
            result = "updated"

        ref.record_uuid = change.record_uuid
        ref.save(update_fields=["record_uuid", "last_synced_at"])

    return result


def pull_changes_for_all_tenants(entity_type: str) -> list[ReconciliationSummary]:
    """
    Прогон pull_changes для всех tenant'ов с включённой интеграцией.

    Tenant считается активным для reconciliation, если у него есть
    хотя бы одна VetisEntityRef — иначе нечего синхронизировать.
    """
    from apps.accounts.models import Tenant

    active_ids = (
        VetisEntityRef.objects.values_list("tenant_id", flat=True).distinct()
    )
    summaries = []
    for tenant in Tenant.objects.filter(id__in=active_ids):
        try:
            summaries.append(pull_changes(tenant, entity_type))
        except Exception as exc:
            logger.error(
                "vetis_reconciliation_tenant_failed",
                tenant_id=str(tenant.id), entity_type=entity_type, error=str(exc),
                exc_info=True,
            )
    return summaries
