"""
Сервис уведомлений — email (async Celery) + in-app.
"""

import structlog

from .models import Notification, NotificationRule

logger = structlog.get_logger(__name__)


def create_notification(
    user,
    title,
    message,
    notification_type: str = "system",
    tenant=None,
    object_type: str = "",
    object_id=None,
):
    """Создать in-app уведомление и при необходимости поставить email в очередь Celery.

    `title` и `message` — строка или функция без аргументов, строящая текст
    через gettext (см. apps.core.i18n.bilingual): тогда уведомление хранится
    на русском и английском и показывается на языке интерфейса.
    """
    from apps.core.i18n import bilingual

    tenant = tenant or user.tenant
    title_ru, title_en = bilingual(title)
    message_ru, message_en = bilingual(message)

    notification = Notification.objects.create(
        user=user,
        title=title_ru,
        title_en=title_en,
        message=message_ru,
        message_en=message_en,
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

    if send_email and user.email:
        _queue_email(notification)

    return notification


def _queue_email(notification: Notification):
    """Поставить email-уведомление в очередь Celery."""
    from django.db import transaction

    from .tasks import send_email_task

    # После коммита: иначе воркер может не найти уведомление (транзакция ещё
    # не зафиксирована) или отправить письмо по откатившейся операции
    notification_id = str(notification.id)
    transaction.on_commit(lambda: send_email_task.delay(notification_id))
    logger.info("email_queued", notification_id=str(notification.id), user=str(notification.user))


def notify_by_event(tenant, event_type: str, title, message, **kwargs):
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
