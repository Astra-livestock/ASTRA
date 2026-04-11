"""
Celery-задачи для Outbox (§3.4, TABLE 8).
- outbox_retry: подбирает pending/failed события и отправляет
- dead_letter_notify: проверяет dead_letter и уведомляет admin
"""

import structlog
from celery import shared_task
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

logger = structlog.get_logger(__name__)


def _ready_filter(now):
    """pending без next_retry_at OR failed с истёкшим backoff."""
    return Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=now)


@shared_task(name="apps.integration.tasks.outbox_retry")
def outbox_retry(batch_size: int = 50):
    """
    Celery Beat: каждые 5 минут.
    Отправляет pending и failed-with-retry события по created_at ASC.

    Race-safety:
    - select_for_update(skip_locked=True) — если в кластере несколько worker'ов,
      каждый берёт свою партию событий и не конфликтует с другими.
    - Транзакция держится только на время выборки + локов;
      собственно HTTP-вызов выполняется ВНЕ транзакции (slow path),
      чтобы не держать лок на время сетевого I/O.
    """
    from .models import OutboxEvent
    from .services import process_outbox_event

    now = timezone.now()

    # Шаг 1: атомарная выборка с локом — собираем id'шники.
    with transaction.atomic():
        locked_ids = list(
            OutboxEvent.objects
            .select_for_update(skip_locked=True)
            .filter(status__in=["pending", "failed"])
            .filter(_ready_filter(now))
            .order_by("created_at")
            .values_list("id", flat=True)[:batch_size]
        )

    if not locked_ids:
        return 0

    # Шаг 2: обработка вне транзакции (HTTP I/O может быть долгим).
    processed = 0
    for event_id in locked_ids:
        try:
            event = OutboxEvent.objects.get(pk=event_id)
        except OutboxEvent.DoesNotExist:
            continue
        try:
            process_outbox_event(event)
            processed += 1
        except Exception as exc:
            logger.error(
                "outbox_retry_event_failed",
                event_id=str(event_id),
                error=str(exc),
            )

    if processed:
        logger.info("outbox_retry_completed", processed=processed)
    return processed


@shared_task(name="apps.integration.tasks.dead_letter_notify")
def dead_letter_notify():
    """
    Celery Beat: каждый час.
    Проверяет dead_letter события и создаёт уведомления для admin (TABLE 8).
    """
    from .models import OutboxEvent

    dead_events = OutboxEvent.objects.filter(status="dead_letter")
    count = dead_events.count()

    if count == 0:
        return

    logger.warning("dead_letter_events_found", count=count)

    # Создаём уведомления для админов каждого tenant
    tenant_ids = dead_events.values_list("tenant_id", flat=True).distinct()

    from apps.accounts.models import User

    for tenant_id in tenant_ids:
        tenant_count = dead_events.filter(tenant_id=tenant_id).count()
        admins = User.objects.filter(tenant_id=tenant_id, role="admin", is_active=True)

        for admin_user in admins:
            try:
                from apps.notifications.services import create_notification
                create_notification(
                    user=admin_user,
                    title="Ошибки интеграции ВетИС",
                    message=f"Обнаружено {tenant_count} событий в мёртвой очереди. "
                            f"Проверьте раздел интеграций.",
                    notification_type="integration_error",
                    tenant=admin_user.tenant,
                )
            except Exception as e:
                logger.error("dead_letter_notify_failed", error=str(e), tenant_id=str(tenant_id))
