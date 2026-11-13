"""
Celery-задачи для уведомлений (§6.1).
- send_email_task: асинхронная отправка email
- send_overdue_vet_reminders: ежедневная проверка просроченных вет. процедур
"""
import smtplib

import structlog
from celery import shared_task
from django.conf import settings
from django.core.mail import send_mail
from django.utils.translation import gettext

logger = structlog.get_logger(__name__)


@shared_task(
    name="apps.notifications.tasks.send_email_task",
    bind=True,
    max_retries=3,
    default_retry_delay=60,
)
def send_email_task(self, notification_id: str):
    """
    Асинхронная отправка email по ID уведомления.
    Retry: до 3 раз с интервалом 60 сек.
    """
    from .models import Notification

    try:
        notification = Notification.objects.select_related("user").get(pk=notification_id)
    except Notification.DoesNotExist:
        logger.warning("email_task_notification_not_found", notification_id=notification_id)
        return

    if notification.email_sent:
        return

    if not notification.user.email:
        logger.warning("email_task_no_email", user=str(notification.user))
        return

    try:
        send_mail(
            subject=gettext('[АСТРА] {title}').format(title=notification.title),
            message=notification.message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[notification.user.email],
            fail_silently=False,
        )
        notification.email_sent = True
        notification.save(update_fields=["email_sent"])
        logger.info("email_sent_async", notification_id=notification_id, user=str(notification.user))

    except (ConnectionError, TimeoutError, smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError) as exc:
        # временный сбой SMTP — повторяем
        logger.warning("email_send_retry", notification_id=notification_id, error=str(exc), exc_info=True)
        raise self.retry(exc=exc) from exc
    except Exception as exc:
        # постоянная ошибка (неверный адрес, авторизация) — повтор не поможет (M6)
        logger.error("email_send_failed", notification_id=notification_id,
                     error_type=type(exc).__name__, error=str(exc), exc_info=True)


@shared_task(name="apps.notifications.tasks.send_overdue_vet_reminders")
def send_overdue_vet_reminders():
    """
    Celery Beat: ежедневно в 07:00.
    Проверяет просроченные ветеринарные планы и создаёт уведомления.
    """
    from django.utils import timezone

    from apps.veterinary.services import mark_overdue

    from .services import notify_by_event

    # Уведомляем только о НОВЫХ просрочках: план переходит в overdue один
    # раз, поэтому одно и то же напоминание не повторяется каждый день (Q-H7).
    today = timezone.localdate()
    overdue_schedules = mark_overdue(today)

    tenant_counts = {}
    for schedule in overdue_schedules:
        tid = schedule.tenant_id
        tenant_counts.setdefault(tid, {"tenant": schedule.tenant, "count": 0, "items": []})
        tenant_counts[tid]["count"] += 1
        if len(tenant_counts[tid]["items"]) < 5:
            target = schedule.animal or schedule.housing_group or "—"
            tenant_counts[tid]["items"].append(
                gettext('  • {get_action_type_display} — {target} (план: {scheduled_date})').format(get_action_type_display=schedule.get_action_type_display(), target=target, scheduled_date=schedule.scheduled_date)
            )

    for data in tenant_counts.values():
        items_text = "\n".join(data["items"])
        extra = gettext('\n  ... и ещё {data}').format(data=data['count'] - 5) if data["count"] > 5 else ""
        notify_by_event(
            tenant=data["tenant"],
            event_type="vet_overdue",
            title=gettext('Просрочено вет. процедур: {data}').format(data=data['count']),
            message=gettext('Следующие процедуры просрочены:\n{items_text}{extra}\n\nПроверьте раздел ветеринарии.').format(items_text=items_text, extra=extra),
        )

    if tenant_counts:
        total = sum(d["count"] for d in tenant_counts.values())
        logger.info("overdue_vet_reminders_sent", tenants=len(tenant_counts), total_overdue=total)
