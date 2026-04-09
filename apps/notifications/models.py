import uuid

from django.db import models


class Notification(models.Model):
    """Уведомление пользователя — email + in-app (§6.1, TABLE 16)."""

    class NotificationType(models.TextChoices):
        VET_SCHEDULE = "vet_schedule", "Ветеринарный план"
        VET_OVERDUE = "vet_overdue", "Просроченная процедура"
        INTEGRATION_ERROR = "integration_error", "Ошибка интеграции"
        WEIGHT_ALERT = "weight_alert", "Оповещение о весе"
        SYSTEM = "system", "Системное"
        IMPORT_COMPLETE = "import_complete", "Импорт завершён"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        "accounts.User",
        on_delete=models.CASCADE,
        related_name="notifications",
        verbose_name="По��учатель",
    )
    title = models.CharField("Заголовок", max_length=255)
    message = models.TextField("Сообщение")
    notification_type = models.CharField(
        "Тип",
        max_length=30,
        choices=NotificationType.choices,
        default=NotificationType.SYSTEM,
    )
    is_read = models.BooleanField("Прочитано", default=False, db_index=True)
    object_type = models.CharField("Тип объекта", max_length=100, blank=True)
    object_id = models.UUIDField("ID объекта", null=True, blank=True)
    email_sent = models.BooleanField("Email отправлен", default=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="notifications",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "Уведомление"
        verbose_name_plural = "Уведомления"
        ordering = ["-created_at"]

    def __str__(self):
        status = "read" if self.is_read else "unread"
        return f"[{status}] {self.title} → {self.user}"


class NotificationRule(models.Model):
    """
    Правила уведомлений — какие типы событий генерируют уведомления
    и по какому каналу (TABLE 16).
    """

    class Channel(models.TextChoices):
        EMAIL = "email", "Email"
        IN_APP = "in_app", "В приложении"
        BOTH = "both", "Оба канала"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event_type = models.CharField(
        "Тип события",
        max_length=50,
        help_text="vet_schedule_due, weight_drop, integration_error и т.д.",
    )
    channel = models.CharField(
        "Канал",
        max_length=10,
        choices=Channel.choices,
        default=Channel.IN_APP,
    )
    is_active = models.BooleanField("Активно", default=True)
    target_roles = models.JSONField(
        "Целевые роли",
        default=list,
        help_text='Список ролей: ["admin", "vet"]',
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="notification_rules",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Правило уведомлений"
        verbose_name_plural = "Правила уведомлений"
        ordering = ["event_type"]

    def __str__(self):
        return f"{self.event_type} → {self.channel}"
