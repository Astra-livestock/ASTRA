"""
Сервис уведомлений — email + in-app (§6.1).
"""

import structlog
from django.conf import settings
from django.core.mail import send_mail

from .models import Notification, NotificationRule

logger = structlog.get_logger(__name__)


def create_notification(
    user,
    title: str,
    message: str,
    notification_type: str = "system",
    tenant=None,
    object_type: str = "",
    object_id=None,
):
    """Создать in-app уведомление и при необходимости отправить email."""
    tenant = tenant or user.tenant

    notification = Notification.objects.create(
        user=user,
        title=title,
        message=message,
        notification_type=notification_type,
        object_type=object_type,
        object_id=object_id,
        tenant=tenant,
    )

    # Проверяем правила — нужен ли email
    rules = NotificationRule.objects.filter(
        tenant=tenant,
        event_type=notification_type,
        is_active=True,
    )

    send_email = False
    for rule in rules:
        if user.role in rule.target_roles:
            if rule.channel in ("email", "both"):
                send_email = True
                break

    if send_email:
        _send_email_notification(notification)

    return notification


def _send_email_notification(notification: Notification):
    """Отправить email-уведомление."""
    try:
        send_mail(
            subject=f"[АСТРА] {notification.title}",
            message=notification.message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[notification.user.email],
            fail_silently=True,
        )
        notification.email_sent = True
        notification.save(update_fields=["email_sent"])
        logger.info("email_notification_sent", user=str(notification.user), title=notification.title)
    except Exception as e:
        logger.error("email_notification_failed", error=str(e), user=str(notification.user))


def notify_by_event(tenant, event_type: str, title: str, message: str, **kwargs):
    """Уведомить всех пользователей по правилам для данного типа события."""
    from apps.accounts.models import User

    rules = NotificationRule.objects.filter(
        tenant=tenant,
        event_type=event_type,
        is_active=True,
    )

    notified = 0
    for rule in rules:
        users = User.objects.filter(
            tenant=tenant,
            role__in=rule.target_roles,
            is_active=True,
        )
        for user in users:
            create_notification(
                user=user,
                title=title,
                message=message,
                notification_type=event_type,
                tenant=tenant,
                **kwargs,
            )
            notified += 1

    return notified
