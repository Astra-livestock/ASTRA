"""
Celery-задачи для Outbox (§3.4, TABLE 8).
- outbox_retry: подбирает pending/failed события и отправляет
- dead_letter_notify: проверяет dead_letter и уведомляет admin
"""

import structlog
from celery import shared_task
from django.utils import timezone

logger = structlog.get_logger(__name__)


@shared_task(name="apps.integration.tasks.outbox_retry")
def outbox_retry():
    """
    Celery Beat: каждые 5 минут.
    Отправляет pending и failed-with-retry события по created_at ASC
    для гарантии хронологического порядка (TABLE 8).
    """
    from .models import OutboxEvent
    from .services import process_outbox_event

    now = timezone.now()

    events = OutboxEvent.objects.filter(
        status__in=["pending", "failed"],
    ).filter(
        models_Q_next_retry_at_ready(now),
    ).order_by("created_at")[:50]

    processed = 0
    for event in events:
        process_outbox_event(event)
        processed += 1

    if processed:
        logger.info("outbox_retry_completed", processed=processed)


def models_Q_next_retry_at_ready(now):
    """Фильтр: pending (без next_retry_at) или failed с наступившим retry."""
    from django.db.models import Q
    return Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=now)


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
