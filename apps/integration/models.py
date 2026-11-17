import uuid
from datetime import timedelta

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy


class OutboxEvent(models.Model):
    """
    Outbox-паттерн для интеграций с ВетИС / Хорриот.

    Реализует двухфазный AMS-протокол ВетИС:
        1. submitApplicationRequest → applicationId (state=AWAITING_RESULT)
        2. receiveApplicationResultRequest (polling, TTL 3 дня) → COMPLETED|REJECTED

    idempotency_key (= local_transaction_id в SOAP-теле) гарантирует отсутствие
    дублей при retry — ВетИС использует его для дедупликации заявок.
    """

    class EventStatus(models.TextChoices):
        PENDING = "pending", gettext_lazy("Ожидает отправки")
        SUBMITTED = "submitted", gettext_lazy("Отправлено в ВетИС")
        AWAITING_RESULT = "awaiting_result", gettext_lazy("Ожидание результата")
        SENT = "sent", gettext_lazy("Принято ВетИС")
        FAILED = "failed", gettext_lazy("Ошибка отправки")
        REJECTED = "rejected", gettext_lazy("Отклонено ВетИС")
        EXPIRED = "expired", gettext_lazy("Срок ответа истёк")
        DEAD_LETTER = "dead_letter", gettext_lazy("Мёртвая очередь")
        # Автоматически отправить нельзя (коррекция/отмена уже переданного в
        # ВетИС события, сбой сохранения ответа) — нужен оператор.
        MANUAL = "manual", gettext_lazy("Требует ручной обработки")
        # Событие учёта отменено до отправки — в ВетИС передавать нечего.
        CANCELLED = "cancelled", gettext_lazy("Отменено до отправки")

    class ApplicationState(models.TextChoices):
        UNKNOWN = "unknown", gettext_lazy("Не определено")
        ACCEPTED = "ACCEPTED", gettext_lazy("Принята к обработке")
        IN_PROCESS = "IN_PROCESS", gettext_lazy("В обработке")
        COMPLETED = "COMPLETED", gettext_lazy("Завершена")
        REJECTED = "REJECTED", gettext_lazy("Отклонена")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    # --- Идемпотентность (контракт с ВетИС) ---
    idempotency_key = models.UUIDField(
        gettext_lazy("Локальный transactionId"),
        unique=True,
        default=uuid.uuid4,
        help_text=gettext_lazy("localTransactionId в SOAP-теле; используется ВетИС для дедупликации"),
    )

    # --- Бизнес-описание события ---
    event_type = models.CharField(
        gettext_lazy("Тип события"),
        max_length=100,
        help_text=gettext_lazy("vet_action.created, weighing.created, animal.updated и т.д."),
    )
    operation_code = models.CharField(
        gettext_lazy("Код операции ВетИС"),
        max_length=50,
        blank=True,
        help_text=gettext_lazy("AMS.HRT.1.RegisterAnimal, AMS.HRT.3.RegisterAnimalVeterinaryEvent и т.д."),
    )
    service_name = models.CharField(
        gettext_lazy("Сервис ВетИС"),
        max_length=80,
        blank=True,
        help_text=gettext_lazy("ApplicationManagementService, EnterpriseService и т.д."),
    )
    payload = models.JSONField(gettext_lazy("Данные события"))

    # --- Связь с локальной сущностью (для reconciliation) ---
    entity_type = models.CharField(
        gettext_lazy("Тип локальной сущности"),
        max_length=80,
        blank=True,
        help_text="animal, vet_event, identifier, transfer, weighing, culling",
    )
    entity_id = models.UUIDField(gettext_lazy("ID локальной сущности"), null=True, blank=True, db_index=True)

    # --- AMS state machine ---
    status = models.CharField(
        gettext_lazy("Статус"),
        max_length=20,
        choices=EventStatus.choices,
        default=EventStatus.PENDING,
        db_index=True,
    )
    application_id = models.CharField(
        gettext_lazy("applicationId ВетИС"),
        max_length=64,
        blank=True,
        db_index=True,
        help_text=gettext_lazy("GUID заявки, возвращённый submitApplicationRequest"),
    )
    application_state = models.CharField(
        gettext_lazy("Состояние заявки в ВетИС"),
        max_length=20,
        choices=ApplicationState.choices,
        default=ApplicationState.UNKNOWN,
        blank=True,
    )

    # --- Retries / polling ---
    attempts = models.PositiveSmallIntegerField(gettext_lazy("Попыток отправки"), default=0)
    # 8 попыток ≈ 1,5 суток повторов (см. RETRY_DELAYS) до мёртвой очереди
    max_attempts = models.PositiveSmallIntegerField(gettext_lazy("Макс. попыток"), default=8)
    next_retry_at = models.DateTimeField(
        gettext_lazy("Следующая попытка"),
        null=True,
        blank=True,
        db_index=True,
        help_text="Exponential backoff",
    )
    poll_attempts = models.PositiveSmallIntegerField(gettext_lazy("Попыток опроса результата"), default=0)
    next_poll_at = models.DateTimeField(
        gettext_lazy("Следующий опрос результата"),
        null=True,
        blank=True,
        db_index=True,
    )
    submitted_at = models.DateTimeField(
        gettext_lazy("Отправлено в ВетИС"),
        null=True,
        blank=True,
        help_text=gettext_lazy("Момент успешного submitApplicationRequest; от него считается TTL 3 дня"),
    )
    sent_at = models.DateTimeField(gettext_lazy("Финально завершено"), null=True, blank=True)
    expires_at = models.DateTimeField(
        gettext_lazy("Срок хранения результата"),
        null=True,
        blank=True,
        help_text=gettext_lazy("submitted_at + 3 дня (TTL receiveApplicationResultRequest)"),
    )

    # --- Результат / диагностика ---
    result_payload = models.JSONField(
        gettext_lazy("Ответ ВетИС"),
        default=dict,
        blank=True,
        help_text=gettext_lazy("Распарсенный SOAP-response (последний)"),
    )
    error = models.TextField(gettext_lazy("Последняя ошибка"), blank=True)
    notified_at = models.DateTimeField(
        gettext_lazy("Администратор уведомлён"),
        null=True,
        blank=True,
        help_text=gettext_lazy("Когда по проблемному событию создано уведомление (dead_letter_notify)"),
    )

    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="outbox_events",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = gettext_lazy("Событие очереди ВетИС")
        verbose_name_plural = gettext_lazy("События очереди ВетИС")
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["status", "next_retry_at"], name="outbox_status_retry_idx"),
            models.Index(fields=["status", "next_poll_at"], name="outbox_status_poll_idx"),
            models.Index(fields=["application_id"], name="outbox_appid_idx"),
        ]

    def __str__(self):
        return f"{self.event_type} [{self.status}] ({self.created_at:%d.%m.%Y %H:%M})"

    # --- State transitions ---

    # Backoff submit-фазы: 1 мин, 5 мин, 30 мин, 2 ч, 6 ч, 12 ч, 12 ч →
    # при max_attempts=8 событие переживает недоступность ВетИС ~1,5 суток.
    RETRY_DELAYS = (60, 300, 1800, 7200, 21600, 43200, 43200)
    # «Аренда» события на время HTTP-вызова: другие воркеры его не берут,
    # а при падении воркера событие вернётся в работу после её истечения.
    LEASE_SECONDS = 300

    def schedule_retry(self):
        """Повтор с экспоненциальной задержкой. error должен быть установлен ДО вызова."""
        delays = self.RETRY_DELAYS
        delay = delays[min(self.attempts, len(delays) - 1)]
        self.attempts += 1
        self.next_retry_at = timezone.now() + timedelta(seconds=delay)
        if self.attempts >= self.max_attempts:
            self.status = self.EventStatus.DEAD_LETTER
        else:
            self.status = self.EventStatus.FAILED
        self.save(update_fields=["attempts", "next_retry_at", "status", "error", "updated_at"])

    def mark_submitted(self, application_id: str):
        """submitApplicationRequest успешно ушёл, получили applicationId."""
        now = timezone.now()
        self.application_id = application_id
        self.application_state = self.ApplicationState.ACCEPTED
        self.status = self.EventStatus.AWAITING_RESULT
        self.submitted_at = now
        self.expires_at = now + timedelta(days=3)
        self.next_poll_at = now + timedelta(seconds=30)
        self.error = ""
        self.save(update_fields=[
            "application_id", "application_state", "status",
            "submitted_at", "expires_at", "next_poll_at", "error", "updated_at",
        ])

    def schedule_next_poll(self):
        """
        Polling backoff для receiveApplicationResultRequest:
        30с, 1 мин, 2 мин, 5 мин, 15 мин, 30 мин, далее 30 мин до expires_at.
        """
        delays = [30, 60, 120, 300, 900, 1800]
        delay = delays[min(self.poll_attempts, len(delays) - 1)]
        self.poll_attempts += 1
        next_poll = timezone.now() + timedelta(seconds=delay)
        if self.expires_at and next_poll > self.expires_at:
            self.status = self.EventStatus.EXPIRED
            self.next_poll_at = None
        else:
            self.next_poll_at = next_poll
        self.save(update_fields=["poll_attempts", "next_poll_at", "status", "updated_at"])

    def mark_in_process(self):
        """ВетИС вернул IN_PROCESS — продолжаем опрос."""
        self.application_state = self.ApplicationState.IN_PROCESS
        self.save(update_fields=["application_state", "updated_at"])
        self.schedule_next_poll()

    def mark_sent(self, result: dict | None = None):
        """ВетИС вернул финальный COMPLETED. Сохраняем результат."""
        self.status = self.EventStatus.SENT
        self.application_state = self.ApplicationState.COMPLETED
        self.sent_at = timezone.now()
        self.next_poll_at = None
        self.error = ""
        if result is not None:
            self.result_payload = result
        self.save(update_fields=[
            "status", "application_state", "sent_at",
            "next_poll_at", "error", "result_payload", "updated_at",
        ])

    def mark_dead_letter(self, reason: str):
        """Финальная неудача без автоповтора (единый переход вместо ручной смены статуса)."""
        self.status = self.EventStatus.DEAD_LETTER
        self.error = reason
        self.next_retry_at = None
        self.next_poll_at = None
        self.save(update_fields=["status", "error", "next_retry_at", "next_poll_at", "updated_at"])

    def mark_manual(self, reason: str):
        """Нужна ручная обработка оператором (см. EventStatus.MANUAL)."""
        self.status = self.EventStatus.MANUAL
        self.error = reason
        self.next_retry_at = None
        self.next_poll_at = None
        self.save(update_fields=["status", "error", "next_retry_at", "next_poll_at", "updated_at"])

    def reset_for_retry(self, *, new_transaction: bool = False):
        """
        Вернуть событие в очередь отправки (кнопка «Повторить» в админке,
        management-команда vetis_retry). new_transaction=True — новый
        localTransactionId: нужен, если прежняя заявка ВетИС отклонена или
        истекла (иначе ВетИС вернёт ту же отклонённую заявку по дедупликации).
        """
        import uuid as _uuid

        self.status = self.EventStatus.PENDING
        self.attempts = 0
        self.poll_attempts = 0
        self.next_retry_at = None
        self.next_poll_at = None
        self.error = ""
        self.notified_at = None
        fields = [
            "status", "attempts", "poll_attempts", "next_retry_at", "next_poll_at",
            "error", "notified_at", "updated_at",
        ]
        if new_transaction:
            self.idempotency_key = _uuid.uuid4()
            self.application_id = ""
            self.application_state = self.ApplicationState.UNKNOWN
            fields += ["idempotency_key", "application_id", "application_state"]
        self.save(update_fields=fields)

    def mark_rejected(self, reason: str, result: dict | None = None):
        """ВетИС вернул REJECTED — финальный отказ, в очередь не возвращаем."""
        self.status = self.EventStatus.REJECTED
        self.application_state = self.ApplicationState.REJECTED
        self.next_poll_at = None
        self.error = reason
        if result is not None:
            self.result_payload = result
        self.save(update_fields=[
            "status", "application_state", "next_poll_at",
            "error", "result_payload", "updated_at",
        ])


class SyncLog(models.Model):
    """Лог синхронизации с внешними системами."""

    class Direction(models.TextChoices):
        OUTBOUND = "outbound", gettext_lazy("Исходящий")
        INBOUND = "inbound", gettext_lazy("Входящий")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    direction = models.CharField(gettext_lazy("Направление"), max_length=10, choices=Direction.choices)
    system = models.CharField(
        gettext_lazy("Система"),
        max_length=50,
        help_text="vetis, herriot, cerberus, mercury",
    )
    operation = models.CharField(
        gettext_lazy("SOAP-операция"),
        max_length=100,
        blank=True,
        help_text=gettext_lazy("submitApplicationRequest, receiveApplicationResultRequest и т.д."),
    )
    event_type = models.CharField(gettext_lazy("Тип бизнес-события"), max_length=100)
    entity_type = models.CharField(gettext_lazy("Тип сущности"), max_length=100, blank=True)
    entity_id = models.UUIDField(gettext_lazy("ID сущности"), null=True, blank=True)
    application_id = models.CharField(
        gettext_lazy("applicationId ВетИС"),
        max_length=64,
        blank=True,
        db_index=True,
    )
    status = models.CharField(gettext_lazy("Статус"), max_length=20, default="ok")
    duration_ms = models.PositiveIntegerField(
        gettext_lazy("Длительность вызова, мс"),
        null=True,
        blank=True,
    )
    request_xml = models.TextField(
        gettext_lazy("Сырой SOAP-запрос"),
        blank=True,
        help_text=gettext_lazy("Хранится для аудита; PII вырезается на уровне сервиса"),
    )
    response_xml = models.TextField(gettext_lazy("Сырой SOAP-ответ"), blank=True)
    details = models.JSONField(gettext_lazy("Детали"), default=dict, blank=True)
    error = models.TextField(gettext_lazy("Ошибка"), blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="sync_logs",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = gettext_lazy("Лог синхронизации")
        verbose_name_plural = gettext_lazy("Логи синхронизации")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["system", "operation", "-created_at"], name="synclog_op_idx"),
        ]

    def __str__(self):
        return f"[{self.direction}] {self.system}.{self.operation or self.event_type} ({self.status})"


class SyncConflictLog(models.Model):
    """
    Конфликты синхронизации для разрешения оператором.
    Per-entity-class conflict resolution.
    """

    class Resolution(models.TextChoices):
        LOCAL = "local", gettext_lazy("Локальная версия")
        REMOTE = "remote", gettext_lazy("Удалённая версия")
        MANUAL = "manual", gettext_lazy("Ручное разрешение")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    entity_type = models.CharField(
        gettext_lazy("Тип сущности"),
        max_length=100,
        help_text=gettext_lazy("animal, vet_action, breed и т.д."),
    )
    entity_id = models.UUIDField(gettext_lazy("ID сущности"))
    field = models.CharField(gettext_lazy("Поле"), max_length=100, blank=True)
    local_value = models.JSONField(gettext_lazy("Локальное значение"))
    remote_value = models.JSONField(gettext_lazy("Удалённое значение"))
    requires_operator = models.BooleanField(
        gettext_lazy("Требует оператора"),
        default=False,
        help_text=gettext_lazy("Отмечается для полей status и current_group и для событий учёта"),
    )
    resolved_at = models.DateTimeField(gettext_lazy("Разрешён"), null=True, blank=True)
    resolved_by = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        verbose_name=gettext_lazy("Разрешил"),
    )
    resolution = models.CharField(
        gettext_lazy("Решение"),
        max_length=20,
        choices=Resolution.choices,
        blank=True,
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="sync_conflicts",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Конфликт синхронизации")
        verbose_name_plural = gettext_lazy("Конфликты синхронизации")
        ordering = ["-created_at"]

    def __str__(self):
        status = "resolved" if self.resolved_at else "pending"
        return f"{self.entity_type}#{self.entity_id} — {self.field} [{status}]"

    ENTITY_LABELS = {
        "animal": gettext_lazy("Животное"),
        "vet_action": gettext_lazy("Ветеринарное действие"),
        "weighing": gettext_lazy("Взвешивание"),
        "transfer": gettext_lazy("Перемещение"),
        "identifier": gettext_lazy("Идентификатор"),
        "breed": gettext_lazy("Порода"),
    }

    def _animal_field(self):
        if self.entity_type != "animal" or not self.field:
            return None
        from apps.core.models import Animal

        try:
            return Animal._meta.get_field(self.field)
        except Exception:
            return None

    @property
    def entity_label(self):
        return self.ENTITY_LABELS.get(self.entity_type, self.entity_type)

    @property
    def field_label(self):
        field = self._animal_field()
        return field.verbose_name if field is not None else self.field

    def _value_label(self, value):
        field = self._animal_field()
        if field is not None and field.choices and isinstance(value, str):
            return dict(field.flatchoices).get(value, value)
        return value

    @property
    def local_display(self):
        return self._value_label(self.local_value)

    @property
    def remote_display(self):
        return self._value_label(self.remote_value)


class VetisEntityRef(models.Model):
    """
    Связка локальной сущности с её представлением в ВетИС.

    ВетИС использует *двойную* идентификацию:
        entity_guid  — постоянный GUID сущности (никогда не меняется)
        record_uuid  — версионный UUID записи (меняется при каждом обновлении)

    Эта таблица — единственное место в системе, где хранится это соответствие.
    Маппер при отправке ModifyAnimalRegistration берёт record_uuid отсюда.
    """

    class Service(models.TextChoices):
        HERRIOT = "herriot", gettext_lazy("Хорриот")
        CERBERUS = "cerberus", gettext_lazy("Цербер")
        MERCURY = "mercury", gettext_lazy("Меркурий")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    local_entity_type = models.CharField(
        gettext_lazy("Тип локальной сущности"),
        max_length=80,
        help_text="animal, identifier, vet_event, transfer, weighing, culling, enterprise",
    )
    local_entity_id = models.UUIDField(gettext_lazy("ID локальной сущности"))

    service = models.CharField(
        gettext_lazy("Сервис ВетИС"),
        max_length=20,
        choices=Service.choices,
        default=Service.HERRIOT,
    )
    entity_guid = models.CharField(
        gettext_lazy("GUID сущности"),
        max_length=64,
        db_index=True,
        help_text=gettext_lazy("Постоянный идентификатор сущности в ВетИС"),
    )
    record_uuid = models.CharField(
        gettext_lazy("UUID версии записи"),
        max_length=64,
        blank=True,
        help_text=gettext_lazy("Версионный идентификатор; обновляется при каждом ModifyXxx"),
    )

    # Дополнительные внешние идентификаторы (например, УНСМ для животных).
    external_number = models.CharField(
        gettext_lazy("Внешний номер"),
        max_length=64,
        blank=True,
        help_text=gettext_lazy("УНСМ, номер eВСД, другие человекочитаемые ID"),
    )

    last_synced_at = models.DateTimeField(gettext_lazy("Последняя синхронизация"), auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="vetis_refs",
        verbose_name=gettext_lazy("Хозяйство"),
    )

    class Meta:
        verbose_name = gettext_lazy("Связь с ВетИС")
        verbose_name_plural = gettext_lazy("Связи с ВетИС")
        constraints = [
            models.UniqueConstraint(
                fields=["service", "local_entity_type", "local_entity_id"],
                name="vetisref_unique_local",
            ),
            models.UniqueConstraint(
                fields=["service", "entity_guid"],
                name="vetisref_unique_remote",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "local_entity_type"], name="vetisref_tenant_type_idx"),
        ]

    def __str__(self):
        return f"{self.service}:{self.local_entity_type}#{self.local_entity_id} → {self.entity_guid}"


class VetisDictionaryEntry(models.Model):
    """
    Кэш справочников Цербера / Хорриот.

    Заполняется management-командой refresh_vetis_dictionaries и периодической
    Celery-задачей (раз в сутки). Используется мапперами для валидации
    `breed_code`, `species_code`, `disease_code` и т.д.

    GUID — это идентификатор справочной записи в Цербере; его подставляют
    в SOAP-payload Хорриот вместо человекочитаемых кодов.
    """

    class DictName(models.TextChoices):
        SPECIES = "species", gettext_lazy("Виды животных")
        BREED = "breed", gettext_lazy("Породы")
        DISEASE = "disease", gettext_lazy("Болезни")
        DRUG = "drug", gettext_lazy("Ветпрепараты")
        UNIT = "unit", gettext_lazy("Единицы измерения")
        REGION = "region", gettext_lazy("Регионы (ОКАТО/ОКТМО)")
        ENTERPRISE_TYPE = "enterprise_type", gettext_lazy("Типы поднадзорных объектов")
        EVENT_TYPE = "event_type", gettext_lazy("Типы вет-событий")
        IDENTIFIER_TYPE = "identifier_type", gettext_lazy("Типы средств маркирования")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    dict_name = models.CharField(
        gettext_lazy("Справочник"),
        max_length=40,
        choices=DictName.choices,
        db_index=True,
    )
    guid = models.CharField(
        gettext_lazy("GUID записи"),
        max_length=64,
        help_text=gettext_lazy("UUID справочной записи в Цербере (подставляется в SOAP-payload)"),
    )
    code = models.CharField(
        gettext_lazy("Краткий код"),
        max_length=64,
        blank=True,
        db_index=True,
        help_text=gettext_lazy("Локальный мнемокод, например 'sheep', 'romanovskaya'"),
    )
    name = models.CharField(gettext_lazy("Название"), max_length=255)
    parent_guid = models.CharField(
        gettext_lazy("GUID родителя"),
        max_length=64,
        blank=True,
        db_index=True,
        help_text=gettext_lazy("Например, breed.parent_guid → species.guid"),
    )
    data = models.JSONField(
        gettext_lazy("Доп. атрибуты"),
        default=dict,
        blank=True,
        help_text=gettext_lazy("Произвольные поля из справочника Цербера"),
    )
    is_active = models.BooleanField(gettext_lazy("Активна"), default=True)
    synced_at = models.DateTimeField(gettext_lazy("Обновлено из Цербера"), auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Запись справочника ВетИС")
        verbose_name_plural = gettext_lazy("Справочники ВетИС")
        ordering = ["dict_name", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["dict_name", "guid"],
                name="vetisdict_unique_guid",
            ),
        ]
        indexes = [
            models.Index(fields=["dict_name", "code"], name="vetisdict_name_code_idx"),
        ]

    def __str__(self):
        return f"[{self.dict_name}] {self.name} ({self.guid})"


class ReconciliationCheckpoint(models.Model):
    """
    Курсор синхронизации изменений из ВетИС per tenant + сущность.

    Celery-задача `pull_vetis_changes` каждый час запрашивает GetXxxChangesList
    с periodBegin = last_synced_at. После успешной обработки курсор двигается
    к periodEnd. Это даёт идемпотентность: повторный запуск не читает то, что
    уже применено.
    """

    class EntityType(models.TextChoices):
        ANIMAL = "animal", gettext_lazy("Животные")
        VET_EVENT = "vet_event", gettext_lazy("Ветеринарные события")
        IDENTIFIER = "identifier", gettext_lazy("Средства маркирования")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.CASCADE,
        related_name="reconciliation_checkpoints",
    )
    entity_type = models.CharField(
        gettext_lazy("Тип сущности"),
        max_length=40,
        choices=EntityType.choices,
    )
    last_synced_at = models.DateTimeField(
        gettext_lazy("Граница уже применённых изменений"),
        null=True,
        blank=True,
        help_text=gettext_lazy("periodEnd последнего успешного запроса GetXxxChangesList"),
    )
    last_run_at = models.DateTimeField(gettext_lazy("Последний запуск"), null=True, blank=True)
    last_success_at = models.DateTimeField(gettext_lazy("Последнее успешное завершение"), null=True, blank=True)
    last_error = models.TextField(gettext_lazy("Последняя ошибка"), blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = gettext_lazy("Курсор сверки")
        verbose_name_plural = gettext_lazy("Курсоры сверки")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "entity_type"],
                name="reconcheckpoint_unique",
            ),
        ]

    def __str__(self):
        return f"{self.tenant_id}:{self.entity_type}@{self.last_synced_at}"


class ReconciliationConflict(models.Model):
    """
    Audit-запись расхождения локальной версии и версии в ВетИС.

    Создаётся, когда reconciliation получает record_uuid, отличающийся от
    нашего VetisEntityRef.record_uuid. Решение (принять / отвергнуть)
    принимает администратор через UI; здесь хранится только детекция.
    """

    class Status(models.TextChoices):
        OPEN = "open", gettext_lazy("Не решён")
        RESOLVED_LOCAL = "resolved_local", gettext_lazy("Оставлена локальная версия")
        RESOLVED_REMOTE = "resolved_remote", gettext_lazy("Принята версия ВетИС")
        IGNORED = "ignored", gettext_lazy("Проигнорирован")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.CASCADE,
        related_name="reconciliation_conflicts",
    )
    entity_type = models.CharField(max_length=40, db_index=True)
    entity_guid = models.CharField(max_length=64, db_index=True)
    local_record_uuid = models.CharField(max_length=64, blank=True)
    remote_record_uuid = models.CharField(max_length=64, blank=True)
    remote_payload = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.OPEN,
        db_index=True,
    )
    detected_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="resolved_reconciliation_conflicts",
    )
    resolution_note = models.TextField(blank=True)

    class Meta:
        verbose_name = gettext_lazy("Конфликт синхронизации")
        verbose_name_plural = gettext_lazy("Конфликты синхронизации")
        ordering = ["-detected_at"]
        indexes = [
            models.Index(fields=["tenant", "status"], name="recon_conflict_status_idx"),
        ]

    def __str__(self):
        return f"{self.entity_type}#{self.entity_guid} ({self.status})"
