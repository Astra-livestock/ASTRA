import uuid

from django.db import models
from django.utils.translation import gettext_lazy


class Notification(models.Model):
    """Уведомление пользователя — email + in-app."""

    class NotificationType(models.TextChoices):
        VET_SCHEDULE = "vet_schedule", gettext_lazy("Ветеринарный план")
        VET_OVERDUE = "vet_overdue", gettext_lazy("Просроченная процедура")
        INTEGRATION_ERROR = "integration_error", gettext_lazy("Ошибка интеграции")
        WEIGHT_ALERT = "weight_alert", gettext_lazy("Оповещение о весе")
        SYSTEM = "system", gettext_lazy("Системное")
        IMPORT_COMPLETE = "import_complete", gettext_lazy("Импорт завершён")
        COUNT_DISCREPANCY = "count_discrepancy", gettext_lazy("Расхождение подсчёта с учётом")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        "accounts.User",
        on_delete=models.CASCADE,
        related_name="notifications",
        verbose_name=gettext_lazy("Получатель"),
    )
    title = models.CharField(gettext_lazy("Заголовок"), max_length=255)
    message = models.TextField(gettext_lazy("Сообщение"))
    title_en = models.CharField(gettext_lazy("Заголовок (англ.)"), max_length=255, blank=True)
    message_en = models.TextField(gettext_lazy("Сообщение (англ.)"), blank=True)
    notification_type = models.CharField(
        gettext_lazy("Тип"),
        max_length=30,
        choices=NotificationType.choices,
        default=NotificationType.SYSTEM,
    )
    is_read = models.BooleanField(gettext_lazy("Прочитано"), default=False, db_index=True)
    object_type = models.CharField(gettext_lazy("Тип объекта"), max_length=100, blank=True)
    object_id = models.UUIDField(gettext_lazy("ID объекта"), null=True, blank=True)
    email_sent = models.BooleanField(gettext_lazy("Email отправлен"), default=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="notifications",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = gettext_lazy("Уведомление")
        verbose_name_plural = gettext_lazy("Уведомления")
        ordering = ["-created_at"]

    def __str__(self):
        status = "read" if self.is_read else "unread"
        return f"[{status}] {self.title} → {self.user}"

    @property
    def display_title(self) -> str:
        """Заголовок на языке интерфейса."""
        from apps.core.models import localized_name

        return localized_name(self.title, self.title_en)

    @property
    def display_message(self) -> str:
        from apps.core.models import localized_name

        return localized_name(self.message, self.message_en)


class NotificationRule(models.Model):
    """
    Правила уведомлений — какие типы событий генерируют уведомления
    и по какому каналу.
    """

    class Channel(models.TextChoices):
        EMAIL = "email", "Email"
        IN_APP = "in_app", gettext_lazy("В приложении")
        BOTH = "both", gettext_lazy("Оба канала")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event_type = models.CharField(
        gettext_lazy("Тип события"),
        max_length=50,
        help_text=gettext_lazy("vet_schedule_due, weight_drop, integration_error и т.д."),
    )
    channel = models.CharField(
        gettext_lazy("Канал"),
        max_length=10,
        choices=Channel.choices,
        default=Channel.IN_APP,
    )
    is_active = models.BooleanField(gettext_lazy("Активно"), default=True)
    target_roles = models.JSONField(
        gettext_lazy("Целевые роли"),
        default=list,
        help_text=gettext_lazy('Список ролей: ["admin", "vet"]'),
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="notification_rules",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Правило уведомлений")
        verbose_name_plural = gettext_lazy("Правила уведомлений")
        ordering = ["event_type"]

    def __str__(self):
        return f"{self.event_type} → {self.channel}"
