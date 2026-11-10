"""
Ретенция растущих таблиц (.full-review P-M7). Ежедневно в 04:30.

Сроки задаются в настройках (дни):
    SYNC_LOG_RETENTION_DAYS      журнал обмена с ВетИС (180)
    NOTIFICATION_RETENTION_DAYS  прочитанные уведомления (180)
    OUTBOX_RETENTION_DAYS        завершённые события outbox: sent / cancelled (365)
    AUDIT_RETENTION_DAYS         журнал аудита (1095 — 3 года; 0 = хранить вечно)
Отозванные токены удаляются после истечения их срока действия.
Проблемные события outbox (DEAD_LETTER, MANUAL и др.) не удаляются никогда.
"""
from datetime import timedelta

import structlog
from celery import shared_task
from django.conf import settings
from django.core.management import call_command
from django.utils import timezone

logger = structlog.get_logger(__name__)


def _days(name, default):
    return int(getattr(settings, name, default))


@shared_task(name="apps.monitoring.tasks.cleanup_old_records")
def cleanup_old_records():
    from apps.accounts.models import UserActionLog
    from apps.integration.models import OutboxEvent, SyncLog
    from apps.licensing.models import TokenBlacklist
    from apps.notifications.models import Notification

    now = timezone.now()
    removed = {}
    removed["sync_logs"] = SyncLog.objects.filter(
        created_at__lt=now - timedelta(days=_days("SYNC_LOG_RETENTION_DAYS", 180)),
    ).delete()[0]
    removed["notifications"] = Notification.objects.filter(
        is_read=True, created_at__lt=now - timedelta(days=_days("NOTIFICATION_RETENTION_DAYS", 180)),
    ).delete()[0]
    removed["outbox"] = OutboxEvent.objects.filter(
        status__in=[OutboxEvent.EventStatus.SENT, OutboxEvent.EventStatus.CANCELLED],
        created_at__lt=now - timedelta(days=_days("OUTBOX_RETENTION_DAYS", 365)),
    ).delete()[0]
    removed["revoked_tokens"] = TokenBlacklist.objects.filter(expires_at__lt=now).delete()[0]
    audit_days = _days("AUDIT_RETENTION_DAYS", 1095)
    if audit_days > 0:
        # QuerySet.delete() — осознанная служебная очистка; Model.delete() запрещён
        removed["audit"] = UserActionLog.objects.filter(
            timestamp__lt=now - timedelta(days=audit_days),
        ).delete()[0]
    call_command("flushexpiredtokens", verbosity=0)  # refresh-токены SimpleJWT
    logger.info("retention_cleanup_done", **removed)
    return removed
