"""
Celery-задачи Outbox / AMS state machine.

Три задачи:
    outbox_retry         — каждые 5 минут, отправляет PENDING/FAILED события
    outbox_poll_results  — каждую минуту, опрашивает AWAITING_RESULT события
    dead_letter_notify   — каждый час, уведомляет admin о DEAD_LETTER

Race-safety:
    select_for_update(skip_locked=True) — несколько worker'ов берут разные
    партии без конфликтов. Транзакция держится только на время выборки;
    HTTP-вызовы выполняются вне транзакции.
"""
from __future__ import annotations

import structlog
from celery import shared_task
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

logger = structlog.get_logger(__name__)


def _ready_filter(now):
    """PENDING без next_retry_at OR FAILED с истёкшим backoff."""
    return Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=now)


def _ready_to_poll(now):
    """AWAITING_RESULT с истёкшим next_poll_at."""
    return Q(next_poll_at__isnull=True) | Q(next_poll_at__lte=now)


def _claim(queryset):
    """Заблокировать строку события (внутри atomic) или None, если её уже
    обрабатывает другой воркер либо статус успел измениться."""
    return queryset.select_for_update(skip_locked=True).first()


# ---------------------------------------------------------------------------
# Submit-фаза
# ---------------------------------------------------------------------------


@shared_task(name="apps.integration.tasks.outbox_retry")
def outbox_retry(batch_size: int = 50):
    """
    Submit-фаза AMS: подбирает PENDING/FAILED-with-retry, отправляет в ВетИС.
    """
    from .models import OutboxEvent
    from .services import process_outbox_event

    now = timezone.now()

    with transaction.atomic():
        locked_ids = list(
            OutboxEvent.objects
            .select_for_update(skip_locked=True)
            .filter(status__in=[
                OutboxEvent.EventStatus.PENDING,
                OutboxEvent.EventStatus.FAILED,
            ])
            .filter(_ready_filter(now))
            .order_by("created_at")
            .values_list("id", flat=True)[:batch_size]
        )

    if not locked_ids:
        return 0

    processed = 0
    for event_id in locked_ids:
        try:
            # Строка блокируется на всё время отправки и статус перепроверяется:
            # параллельный запуск задачи (несколько воркеров) пропустит событие,
            # а не отправит его в ВетИС второй раз.
            with transaction.atomic():
                event = _claim(
                    OutboxEvent.objects.filter(
                        pk=event_id,
                        status__in=[OutboxEvent.EventStatus.PENDING, OutboxEvent.EventStatus.FAILED],
                    ).filter(_ready_filter(now))
                )
                if event is None:
                    continue
                process_outbox_event(event)
            processed += 1
        except Exception as exc:
            logger.error(
                "outbox_retry_event_failed",
                event_id=str(event_id), error=str(exc),
            )

    if processed:
        logger.info("outbox_retry_completed", processed=processed)
    return processed


# ---------------------------------------------------------------------------
# Poll-фаза
# ---------------------------------------------------------------------------


@shared_task(name="apps.integration.tasks.outbox_poll_results")
def outbox_poll_results(batch_size: int = 100):
    """
    Poll-фаза AMS: опрашивает AWAITING_RESULT события.

    Запускается каждую минуту. Каждое событие имеет свой next_poll_at
    с exponential backoff (30с → 30 мин), так что polling не флудит.
    """
    from .models import OutboxEvent
    from .services import poll_outbox_event

    now = timezone.now()

    with transaction.atomic():
        locked_ids = list(
            OutboxEvent.objects
            .select_for_update(skip_locked=True)
            .filter(status=OutboxEvent.EventStatus.AWAITING_RESULT)
            .filter(_ready_to_poll(now))
            .order_by("submitted_at")
            .values_list("id", flat=True)[:batch_size]
        )

    if not locked_ids:
        return 0

    polled = 0
    for event_id in locked_ids:
        try:
            with transaction.atomic():
                event = _claim(
                    OutboxEvent.objects.filter(
                        pk=event_id, status=OutboxEvent.EventStatus.AWAITING_RESULT,
                    ).filter(_ready_to_poll(now))
                )
                if event is None:
                    continue
                poll_outbox_event(event)
            polled += 1
        except Exception as exc:
            logger.error(
                "outbox_poll_event_failed",
                event_id=str(event_id), error=str(exc),
            )

    if polled:
        logger.info("outbox_poll_completed", polled=polled)
    return polled


# ---------------------------------------------------------------------------
# Dead-letter уведомления
# ---------------------------------------------------------------------------


@shared_task(name="apps.integration.tasks.reconcile_vetis_changes")
def reconcile_vetis_changes():
    """
    Раз в час: pull изменений из Хорриот для всех активных tenant'ов.

    Тянет изменения по трём сущностям (animal, vet_event, identifier) —
    затем сопоставляет record_uuid и создаёт ReconciliationConflict при
    расхождении локальной и удалённой версии.
    """
    from .reconciliation import pull_changes_for_all_tenants

    totals = {"fetched": 0, "updated": 0, "conflicts": 0, "unknown": 0}
    for entity_type in ("animal", "vet_event", "identifier"):
        summaries = pull_changes_for_all_tenants(entity_type)
        for s in summaries:
            totals["fetched"] += s.fetched
            totals["updated"] += s.updated
            totals["conflicts"] += s.conflicts
            totals["unknown"] += s.unknown
    if totals["fetched"]:
        logger.info("vetis_reconciliation_tick_completed", **totals)
    return totals


@shared_task(name="apps.integration.tasks.refresh_vetis_dictionaries")
def refresh_vetis_dictionaries():
    """
    Раз в сутки: полная синхронизация справочников Цербера в локальный кэш.

    В dev (VETIS_ENV=mock) возвращает фиксированный набор записей из
    MockDictionaryServiceClient. В prod делает SOAP-запросы к DictionaryService.
    """
    from .dictionaries import refresh_all_dictionaries

    results = refresh_all_dictionaries()
    total_fetched = sum(r.fetched for r in results)
    total_created = sum(r.created for r in results)
    total_updated = sum(r.updated for r in results)
    logger.info(
        "vetis_dictionaries_refresh_completed",
        dicts=len(results),
        fetched=total_fetched, created=total_created, updated=total_updated,
    )
    return {"dicts": len(results), "fetched": total_fetched}


@shared_task(name="apps.integration.tasks.dead_letter_notify")
def dead_letter_notify():
    """
    Каждый час: dead_letter / rejected / expired события → нотификация admin.

    Отдельные подсчёты для разных финальных-неуспешных статусов, чтобы
    в письме админу было понятно, нужно ли вмешательство человека.
    """
    from .models import OutboxEvent

    failed_statuses = [
        OutboxEvent.EventStatus.DEAD_LETTER,
        OutboxEvent.EventStatus.REJECTED,
        OutboxEvent.EventStatus.EXPIRED,
    ]
    bad_events = OutboxEvent.objects.filter(status__in=failed_statuses)
    count = bad_events.count()

    if count == 0:
        return

    logger.warning("vetis_failed_events_found", count=count)

    from django.core.cache import cache

    from apps.accounts.models import User

    tenant_ids = bad_events.values_list("tenant_id", flat=True).distinct()
    for tenant_id in tenant_ids:
        per_tenant = bad_events.filter(tenant_id=tenant_id)

        # Уведомляем только при появлении НОВЫХ проблемных событий —
        # иначе админ каждый час получал бы одно и то же.
        current_ids = {str(pk) for pk in per_tenant.values_list("id", flat=True)}
        cache_key = f"vetis_dlq_notified:{tenant_id}"
        try:
            notified_ids = cache.get(cache_key) or set()
        except Exception:
            notified_ids = set()
        if current_ids <= notified_ids:
            continue
        try:
            cache.set(cache_key, current_ids, 30 * 24 * 3600)
        except Exception:
            pass

        breakdown = {
            status: per_tenant.filter(status=status).count()
            for status in failed_statuses
        }

        admins = User.objects.filter(tenant_id=tenant_id, role="admin", is_active=True)
        for admin_user in admins:
            try:
                from apps.notifications.services import create_notification
                create_notification(
                    user=admin_user,
                    title="Ошибки интеграции ВетИС",
                    message=(
                        f"DLQ: {breakdown.get('dead_letter', 0)}, "
                        f"REJECTED: {breakdown.get('rejected', 0)}, "
                        f"EXPIRED: {breakdown.get('expired', 0)}. "
                        f"Откройте раздел интеграций для разбора."
                    ),
                    notification_type="integration_error",
                    tenant=admin_user.tenant,
                )
            except Exception as e:
                logger.error(
                    "dead_letter_notify_failed",
                    error=str(e), tenant_id=str(tenant_id),
                )
