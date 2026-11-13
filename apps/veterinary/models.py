import uuid

from django.db import models
from django.utils.translation import gettext_lazy
from simple_history.models import HistoricalRecords

from apps.core.mixins import TenantFKValidationMixin
from apps.core.models import BaseEvent


class VetDrug(models.Model):
    """Справочник ветеринарных препаратов (§6.1, TABLE 14)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(gettext_lazy("Название"), max_length=255)
    active_ingredient = models.CharField(gettext_lazy("Действующее вещество"), max_length=255, blank=True)
    manufacturer = models.CharField(gettext_lazy("Производитель"), max_length=255, blank=True)
    withdrawal_period_meat_days = models.PositiveSmallIntegerField(
        gettext_lazy("Срок ожидания (мясо), дней"),
        default=0,
        help_text=gettext_lazy("Срок до убоя после применения"),
    )
    withdrawal_period_milk_days = models.PositiveSmallIntegerField(
        gettext_lazy("Срок ожидания (молоко), дней"),
        default=0,
        help_text=gettext_lazy("Срок до использования молока после применения"),
    )
    storage_conditions = models.CharField(gettext_lazy("Условия хранения"), max_length=255, blank=True)
    is_active = models.BooleanField(gettext_lazy("Активен"), default=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="vet_drugs",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Ветпрепарат")
        verbose_name_plural = gettext_lazy("Ветпрепараты")
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "name"],
                name="vetdrug_unique_tenant_name",
            ),
        ]

    def __str__(self):
        return self.name


class VeterinaryAction(BaseEvent):
    """
    Ветеринарное действие (§6.1, TABLE 14).
    Расширяет BaseEvent — immutable + correction policy.
    RBAC: создание и коррекция — admin, vet.
    """

    tenant_fk_fields = ["animal", "drug"]

    class ActionType(models.TextChoices):
        VACCINATION = "vaccination", gettext_lazy("Вакцинация")
        TREATMENT = "treatment", gettext_lazy("Лечение")
        INSPECTION = "inspection", gettext_lazy("Осмотр")
        DEWORMING = "deworming", gettext_lazy("Дегельминтизация")
        SURGERY = "surgery", gettext_lazy("Хирургия")
        DIAGNOSTIC = "diagnostic", gettext_lazy("Диагностика")
        PREVENTIVE = "preventive", gettext_lazy("Профилактика")

    action_type = models.CharField(
        gettext_lazy("Тип действия"),
        max_length=20,
        choices=ActionType.choices,
    )
    drug = models.ForeignKey(
        VetDrug,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="actions",
        verbose_name=gettext_lazy("Препарат"),
    )
    dose = models.CharField(gettext_lazy("Дозировка"), max_length=100, blank=True)
    diagnosis = models.TextField(gettext_lazy("Диагноз"), blank=True)
    result = models.TextField(gettext_lazy("Результат / заключение"), blank=True)
    body_temperature = models.DecimalField(
        gettext_lazy("Температура тела"),
        max_digits=4,
        decimal_places=1,
        null=True,
        blank=True,
    )
    next_scheduled_date = models.DateField(
        gettext_lazy("Дата следующего действия"),
        null=True,
        blank=True,
        help_text=gettext_lazy("Для планирования повторных процедур"),
    )

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = gettext_lazy("Ветеринарное действие")
        verbose_name_plural = gettext_lazy("Ветеринарные действия")

    def __str__(self):
        return f"{self.animal} — {self.get_action_type_display()} ({self.event_date})"


class VetSchedule(TenantFKValidationMixin, models.Model):
    """Плановые ветеринарные мероприятия."""

    tenant_fk_fields = ["animal", "housing_group", "drug"]

    class Status(models.TextChoices):
        PLANNED = "planned", gettext_lazy("Запланировано")
        COMPLETED = "completed", gettext_lazy("Выполнено")
        OVERDUE = "overdue", gettext_lazy("Просрочено")
        CANCELLED = "cancelled", gettext_lazy("Отменено")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    animal = models.ForeignKey(
        "core.Animal",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="vet_schedules",
        verbose_name=gettext_lazy("Животное"),
    )
    housing_group = models.ForeignKey(
        "core.HousingGroup",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="vet_schedules",
        verbose_name=gettext_lazy("Группа"),
        help_text=gettext_lazy("Для групповых мероприятий"),
    )
    action_type = models.CharField(
        gettext_lazy("Тип действия"),
        max_length=20,
        choices=VeterinaryAction.ActionType.choices,
    )
    drug = models.ForeignKey(
        VetDrug,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="schedules",
        verbose_name=gettext_lazy("Препарат"),
    )
    scheduled_date = models.DateField(gettext_lazy("Запланированная дата"))
    status = models.CharField(
        gettext_lazy("Статус"),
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
        verbose_name=gettext_lazy("Связанное действие"),
    )
    note = models.TextField(gettext_lazy("Примечание"), blank=True)
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        related_name="vet_schedules_created",
        verbose_name=gettext_lazy("Создал"),
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="vet_schedules",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = gettext_lazy("Ветеринарный план")
        verbose_name_plural = gettext_lazy("Ветеринарные планы")
        ordering = ["scheduled_date"]

    def __str__(self):
        target = self.animal or self.housing_group or "—"
        return f"{self.get_action_type_display()} — {target} ({self.scheduled_date})"
