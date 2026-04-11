import uuid

from django.db import models
from django.utils import timezone


class OutboxEvent(models.Model):
    """
    Outbox-паттерн для интеграций с ВетИС / Хорриот (§3.4, TABLE 8).
    idempotency_key гарантирует отсутствие дублей при retry.
    """

    class EventStatus(models.TextChoices):
        PENDING = "pending", "Ожидает"
        SENT = "sent", "Отправлено"
        FAILED = "failed", "Ошибка"
        DEAD_LETTER = "dead_letter", "Мёртвая очередь"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    idempotency_key = models.UUIDField(
        "Ключ идемпотентности",
        unique=True,
        default=uuid.uuid4,
        help_text="Отправляется в X-Idempotency-Key заголовке",
    )
    event_type = models.CharField(
        "Тип события",
        max_length=100,
        help_text="vet_action.created, weighing.created, animal.updated и т.д.",
    )
    payload = models.JSONField("Данные события")
    status = models.CharField(
        "Статус",
        max_length=20,
        choices=EventStatus.choices,
        default=EventStatus.PENDING,
        db_index=True,
    )
    attempts = models.PositiveSmallIntegerField("Попыток отправки", default=0)
    max_attempts = models.PositiveSmallIntegerField("Макс. попыток", default=5)
    next_retry_at = models.DateTimeField(
        "Следующая попытка",
        null=True,
        blank=True,
        db_index=True,
        help_text="Exponential backoff",
    )
    sent_at = models.DateTimeField("Отправлено", null=True, blank=True)
    error = models.TextField("Последняя ошибка", blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="outbox_events",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "Outbox-событие"
        verbose_name_plural = "Outbox-события"
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.event_type} [{self.status}] ({self.created_at:%d.%m.%Y %H:%M})"

    def schedule_retry(self):
        """
        Exponential backoff: 1 мин, 5 мин, 30 мин, 2 ч, 12 ч.
        Сохраняет последнюю ошибку (error должен быть установлен ДО вызова).
        """
        delays = [60, 300, 1800, 7200, 43200]
        delay = delays[min(self.attempts, len(delays) - 1)]
        self.attempts += 1
        self.next_retry_at = timezone.now() + timezone.timedelta(seconds=delay)
        if self.attempts >= self.max_attempts:
            self.status = self.EventStatus.DEAD_LETTER
        else:
            self.status = self.EventStatus.FAILED
        # Включаем error в update_fields, чтобы трекать причину последней неудачи.
        self.save(update_fields=["attempts", "next_retry_at", "status", "error"])

    def mark_sent(self):
        self.status = self.EventStatus.SENT
        self.sent_at = timezone.now()
        # Очищаем error при успешной отправке, но сохраняем предыдущие attempts.
        self.error = ""
        self.save(update_fields=["status", "sent_at", "error"])


class SyncLog(models.Model):
    """Лог синхронизации с внешними системами."""

    class Direction(models.TextChoices):
        OUTBOUND = "outbound", "Исходящий"
        INBOUND = "inbound", "Входящий"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    direction = models.CharField("Направление", max_length=10, choices=Direction.choices)
    system = models.CharField(
        "Система",
        max_length=50,
        help_text="vetis, horriot, fnc",
    )
    event_type = models.CharField("Тип события", max_length=100)
    entity_type = models.CharField("Тип сущности", max_length=100, blank=True)
    entity_id = models.UUIDField("ID сущности", null=True, blank=True)
    status = models.CharField("Статус", max_length=20, default="ok")
    details = models.JSONField("Детали", default=dict, blank=True)
    error = models.TextField("Ошибка", blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="sync_logs",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "Лог синхронизации"
        verbose_name_plural = "Логи синхронизации"
        ordering = ["-created_at"]

    def __str__(self):
        return f"[{self.direction}] {self.system} — {self.event_type} ({self.status})"


class SyncConflictLog(models.Model):
    """
    Конфликты синхронизации для разрешения оператором (§3.5, TABLE 9).
    Per-entity-class conflict resolution.
    """

    class Resolution(models.TextChoices):
        LOCAL = "local", "Локальная версия"
        REMOTE = "remote", "Удалённая версия"
        MANUAL = "manual", "Ручное разрешение"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    entity_type = models.CharField(
        "Тип сущности",
        max_length=100,
        help_text="animal, vet_action, breed и т.д.",
    )
    entity_id = models.UUIDField("ID сущности")
    field = models.CharField("Поле", max_length=100, blank=True)
    local_value = models.JSONField("Локальное значение")
    remote_value = models.JSONField("Удалённое значение")
    requires_operator = models.BooleanField(
        "Требует оператора",
        default=False,
        help_text="True для полей: status, current_group и доменных событий",
    )
    resolved_at = models.DateTimeField("Разрешён", null=True, blank=True)
    resolved_by = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        verbose_name="Разрешил",
    )
    resolution = models.CharField(
        "Решение",
        max_length=20,
        choices=Resolution.choices,
        blank=True,
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="sync_conflicts",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Конфликт синхронизации"
        verbose_name_plural = "Конфликты синхронизации"
        ordering = ["-created_at"]

    def __str__(self):
        status = "resolved" if self.resolved_at else "pending"
        return f"{self.entity_type}#{self.entity_id} — {self.field} [{status}]"
