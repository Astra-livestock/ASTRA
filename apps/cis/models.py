"""
Phase 5 — справочник стран и журнал экспорта в гос-системы СНГ.

CountryProfile — единственное место, где хранятся параметры локализации
страны (валюта, единицы, гос-система, формат идентификаторов).

GovExportJob — журнал экспортных заданий в гос-системы (РФ ВетИС, КЗ ИСЖ,
БР АИС). Реальные отправки в Цербер/Хорриот идут через apps.integration
Outbox; сюда попадают экспорты в страны, для которых нет SOAP-клиента.
"""
import uuid

from django.db import models
from django.utils import timezone


class CountryProfile(models.Model):
    """
    Справочник стран: валюта, локаль, единицы, гос-система. Загружается
    миграцией данных (data migration) из bootstrap_country_profiles.

    Read-only-в-проде (только админ редактирует через Django admin), но не
    отмечен как immutable, чтобы оставалось пространство для дополнения
    в новых релизах (например, новая валюта Кыргызстана).
    """

    class GovSystem(models.TextChoices):
        VETIS = "vetis", "ВетИС / Хорриот (РФ)"
        ISJ_KZ = "isj_kz", "ИСЖ (Казахстан)"
        AIS_BY = "ais_by", "АИС-Прослеживаемость (Беларусь)"
        UZAGRO = "uzagro", "УзАгро (Узбекистан)"
        AGROKG = "agrokg", "АгроКР (Кыргызстан)"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(
        "Код ISO-3166-1 alpha-2",
        max_length=2,
        unique=True,
    )
    name_ru = models.CharField("Название (рус.)", max_length=80)
    currency_code = models.CharField("Валюта (ISO-4217)", max_length=3)
    currency_symbol = models.CharField("Символ валюты", max_length=8, blank=True)
    currency_decimals = models.PositiveSmallIntegerField(
        "Знаков после запятой", default=2,
    )
    locale = models.CharField(
        "Базовая локаль (BCP-47)",
        max_length=10,
        default="ru-RU",
    )
    weight_unit = models.CharField("Единица массы", max_length=10, default="kg")
    distance_unit = models.CharField("Единица расстояния", max_length=10, default="km")
    date_format = models.CharField(
        "Формат даты",
        max_length=20,
        default="%d.%m.%Y",
    )
    gov_system = models.CharField(
        "Гос-система учёта животных",
        max_length=20,
        choices=GovSystem.choices,
    )
    gov_system_url = models.URLField(
        "URL гос-системы (документация / личный кабинет)",
        blank=True,
    )
    identifier_length = models.PositiveSmallIntegerField(
        "Длина национального идентификатора животного",
        default=14,
        help_text="Например, 14 для УИН Хорриот РФ. 0 = не регламентировано.",
    )
    timezone = models.CharField(
        "Часовой пояс (по умолчанию)",
        max_length=40,
        default="Europe/Moscow",
    )
    is_active = models.BooleanField("Активна", default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Профиль страны"
        verbose_name_plural = "Профили стран СНГ"
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} — {self.name_ru} ({self.currency_code})"


class GovExportJob(models.Model):
    """
    Задание на экспорт данных в гос-систему. Поддерживает страны, для которых
    нет SOAP-клиента (КЗ, БР, УЗ, КГ): результат — файл (CSV/JSON/XML),
    который оператор скачивает и загружает вручную в личный кабинет.

    Для РФ задания этого типа не используются — там есть прямой Outbox →
    SOAP в apps.integration. См. apps.cis.adapters.factory.
    """

    class JobType(models.TextChoices):
        ANIMAL_REGISTRY = "animal_registry", "Реестр животных"
        VET_EVENTS = "vet_events", "Ветеринарные события"
        IDENTIFIERS = "identifiers", "Средства маркирования"
        TRANSFERS = "transfers", "Перемещения"
        CULLINGS = "cullings", "Выбытия"
        FULL = "full", "Полная выгрузка"

    class Format(models.TextChoices):
        CSV = "csv", "CSV"
        JSON = "json", "JSON"
        XML = "xml", "XML"

    class Status(models.TextChoices):
        DRAFT = "draft", "Черновик"
        QUEUED = "queued", "В очереди"
        IN_PROGRESS = "in_progress", "Готовится"
        READY = "ready", "Готов к скачиванию"
        SUBMITTED = "submitted", "Отправлен оператором"
        ACCEPTED = "accepted", "Принят гос-системой"
        REJECTED = "rejected", "Отклонён"
        ERROR = "error", "Ошибка"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    country_code = models.CharField("Код страны", max_length=2, db_index=True)
    gov_system = models.CharField(
        "Гос-система",
        max_length=20,
        choices=CountryProfile.GovSystem.choices,
    )
    job_type = models.CharField(
        "Тип выгрузки",
        max_length=30,
        choices=JobType.choices,
    )
    file_format = models.CharField(
        "Формат файла",
        max_length=10,
        choices=Format.choices,
        default=Format.CSV,
    )
    status = models.CharField(
        "Статус",
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
        db_index=True,
    )
    period_from = models.DateField("Период с", null=True, blank=True)
    period_to = models.DateField("Период по", null=True, blank=True)
    record_count = models.PositiveIntegerField(
        "Подготовлено записей", default=0,
    )
    payload = models.JSONField("Данные выгрузки", default=dict, blank=True)
    file_path = models.CharField(
        "Путь к файлу (относительный)",
        max_length=500,
        blank=True,
    )
    operator_note = models.TextField(
        "Примечание оператора",
        blank=True,
        help_text="Например, дата ручной отправки в личный кабинет, номер заявки.",
    )
    error = models.TextField("Ошибка", blank=True)

    requested_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        related_name="cis_export_jobs",
        verbose_name="Создал",
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="cis_export_jobs",
        verbose_name="Хозяйство",
    )

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    submitted_at = models.DateTimeField("Отправлено оператором", null=True, blank=True)

    class Meta:
        verbose_name = "Экспортное задание (СНГ)"
        verbose_name_plural = "Экспортные задания СНГ"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "status"], name="cis_export_status_idx"),
            models.Index(fields=["country_code", "gov_system"], name="cis_export_country_idx"),
        ]

    def __str__(self):
        return f"{self.country_code}/{self.gov_system}: {self.job_type} [{self.status}]"

    def mark_ready(self, *, file_path: str, record_count: int):
        self.file_path = file_path
        self.record_count = record_count
        self.status = self.Status.READY
        self.save(update_fields=["file_path", "record_count", "status", "updated_at"])

    def mark_submitted(self, *, note: str = ""):
        self.status = self.Status.SUBMITTED
        self.submitted_at = timezone.now()
        if note:
            self.operator_note = note
        self.save(update_fields=["status", "submitted_at", "operator_note", "updated_at"])

    def mark_error(self, message: str):
        self.status = self.Status.ERROR
        self.error = message
        self.save(update_fields=["status", "error", "updated_at"])
