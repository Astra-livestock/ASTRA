import uuid

from django.db import models
from simple_history.models import HistoricalRecords

from apps.core.mixins import TenantFKValidationMixin
from apps.core.models import BaseEvent


class VetDrug(models.Model):
    """Справочник ветеринарных препаратов (§6.1, TABLE 14)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField("Название", max_length=255)
    active_ingredient = models.CharField("Действующее вещество", max_length=255, blank=True)
    manufacturer = models.CharField("Производитель", max_length=255, blank=True)
    withdrawal_period_meat_days = models.PositiveSmallIntegerField(
        "Срок ожидания (мясо), дней",
        default=0,
        help_text="Срок до убоя после применения",
    )
    withdrawal_period_milk_days = models.PositiveSmallIntegerField(
        "Срок ожидания (молоко), дней",
        default=0,
        help_text="Срок до использования молока после применения",
    )
    storage_conditions = models.CharField("Условия хранения", max_length=255, blank=True)
    is_active = models.BooleanField("Активен", default=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="vet_drugs",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Ветпрепарат"
        verbose_name_plural = "Ветпрепараты"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "name"],
                name="vetdrug_unique_tenant_name",
            ),
        ]

    def __str__(self):
        return self.name


class VeterinaryAction(TenantFKValidationMixin, BaseEvent):
    """
    Ветеринарное действие (§6.1, TABLE 14).
    Расширяет BaseEvent — immutable + correction policy.
    RBAC: создание и коррекция — admin, vet.
    """

    tenant_fk_fields = ["animal", "drug"]

    class ActionType(models.TextChoices):
        VACCINATION = "vaccination", "Вакцинация"
        TREATMENT = "treatment", "Лечение"
        INSPECTION = "inspection", "Осмотр"
        DEWORMING = "deworming", "Дегельминтизация"
        SURGERY = "surgery", "Хирургия"
        DIAGNOSTIC = "diagnostic", "Диагностика"
        PREVENTIVE = "preventive", "Профилактика"

    action_type = models.CharField(
        "Тип действия",
        max_length=20,
        choices=ActionType.choices,
    )
    drug = models.ForeignKey(
        VetDrug,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="actions",
        verbose_name="Препарат",
    )
    dose = models.CharField("Дозировка", max_length=100, blank=True)
    diagnosis = models.TextField("Диагноз", blank=True)
    result = models.TextField("Результат / заключение", blank=True)
    body_temperature = models.DecimalField(
        "Температура тела",
        max_digits=4,
        decimal_places=1,
        null=True,
        blank=True,
    )
    next_scheduled_date = models.DateField(
        "Дата следующего действия",
        null=True,
        blank=True,
        help_text="Для планирования повторных процедур",
    )

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = "Ветеринарное действие"
        verbose_name_plural = "Ветеринарные действия"

    def __str__(self):
        return f"{self.animal} — {self.get_action_type_display()} ({self.event_date})"


class VetSchedule(TenantFKValidationMixin, models.Model):
    """Плановые ветеринарные мероприятия."""

    tenant_fk_fields = ["animal", "housing_group", "drug"]

    class Status(models.TextChoices):
        PLANNED = "planned", "Запланировано"
        COMPLETED = "completed", "Выполнено"
        OVERDUE = "overdue", "Просрочено"
        CANCELLED = "cancelled", "Отменено"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    animal = models.ForeignKey(
        "core.Animal",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="vet_schedules",
        verbose_name="Животное",
    )
    housing_group = models.ForeignKey(
        "core.HousingGroup",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="vet_schedules",
        verbose_name="Группа",
        help_text="Для групповых мероприятий",
    )
    action_type = models.CharField(
        "Тип действия",
        max_length=20,
        choices=VeterinaryAction.ActionType.choices,
    )
    drug = models.ForeignKey(
        VetDrug,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="schedules",
        verbose_name="Препарат",
    )
    scheduled_date = models.DateField("Запланированная дата")
    status = models.CharField(
        "Статус",
        max_length=20,
        choices=Status.choices,
        default=Status.PLANNED,
    )
    completed_action = models.ForeignKey(
        VeterinaryAction,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="schedule_source",
        verbose_name="Связанное действие",
    )
    note = models.TextField("Примечание", blank=True)
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        related_name="vet_schedules_created",
        verbose_name="Создал",
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="vet_schedules",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Ветеринарный план"
        verbose_name_plural = "Ветеринарные планы"
        ordering = ["scheduled_date"]

    def __str__(self):
        target = self.animal or self.housing_group or "—"
        return f"{self.get_action_type_display()} — {target} ({self.scheduled_date})"
