"""
Phase 5 — рационы FarmOS СНГ.

Связь между кормовым складом (apps.feed) и группами животных (apps.core).

Модель:
    Ration              — рецепт рациона (название, целевой вид, статус продуктивности).
    RationLine          — строка рациона: feed_item × количество на голову/день.
    RationAssignment    — назначение рациона группе на интервал.
    FeedingRecord       — фактическая выдача (списывает корм через FIFO + создаёт CostEntry).
"""
import uuid
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models
from simple_history.models import HistoricalRecords

from apps.core.mixins import TenantFKValidationMixin


class Ration(models.Model):
    """
    Рацион — рецепт суточного кормления для группы животных.

    target_species опционален: рацион может подходить нескольким видам.
    target_status — продуктивная стадия (растущие, лактирующие, сухостой и т.д.).
    """

    class TargetStatus(models.TextChoices):
        GROWING = "growing", "Растущие"
        LACTATING = "lactating", "Лактирующие"
        DRY = "dry", "Сухостой"
        BREEDING = "breeding", "Племенные"
        FATTENING = "fattening", "Откорм"
        MAINTENANCE = "maintenance", "Поддержание"
        OTHER = "other", "Другое"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField("Название", max_length=200)
    target_species = models.ForeignKey(
        "core.Species",
        null=True, blank=True,
        on_delete=models.PROTECT,
        related_name="rations",
        verbose_name="Целевой вид",
    )
    target_status = models.CharField(
        "Стадия продуктивности",
        max_length=20,
        choices=TargetStatus.choices,
        default=TargetStatus.MAINTENANCE,
    )
    description = models.TextField("Описание / комментарий", blank=True)
    is_active = models.BooleanField("Активен", default=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="rations",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = "Рацион"
        verbose_name_plural = "Рационы"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "name"],
                name="ration_unique_tenant_name",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def total_cost_per_head_per_day(self) -> Decimal:
        """Совокупная стоимость рациона на голову в день — кэш на уровне свойства."""
        total = Decimal("0")
        for line in self.lines.select_related("feed_item").all():
            total += line.daily_cost_per_head()
        return total


class RationLine(TenantFKValidationMixin, models.Model):
    """
    Строка рациона: какой корм и сколько на голову в день.
    """

    tenant_fk_fields = ["ration", "feed_item"]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    ration = models.ForeignKey(
        Ration,
        on_delete=models.CASCADE,
        related_name="lines",
        verbose_name="Рацион",
    )
    feed_item = models.ForeignKey(
        "feed.FeedItem",
        on_delete=models.PROTECT,
        related_name="ration_lines",
        verbose_name="Корм",
    )
    quantity_per_head_per_day = models.DecimalField(
        "Норма на голову в день",
        max_digits=12, decimal_places=3,
    )
    unit = models.CharField(
        "Единица измерения",
        max_length=10,
        default="kg",
    )
    note = models.CharField("Примечание", max_length=200, blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="ration_lines",
        verbose_name="Хозяйство",
    )

    class Meta:
        verbose_name = "Строка рациона"
        verbose_name_plural = "Строки рационов"
        ordering = ["ration", "feed_item__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["ration", "feed_item"],
                name="rationline_unique_ration_item",
            ),
        ]

    def __str__(self):
        return f"{self.ration.name}: {self.feed_item.name} × {self.quantity_per_head_per_day} {self.unit}"

    def clean(self):
        super().clean()
        if self.quantity_per_head_per_day is not None and self.quantity_per_head_per_day < 0:
            raise ValidationError({"quantity_per_head_per_day": "Норма не может быть отрицательной."})

    def daily_cost_per_head(self) -> Decimal:
        """
        Стоимость строки на голову в день — берём среднюю стоимость из последних
        FeedBatch для feed_item. Если партий нет — 0.
        """
        from apps.feed.models import FeedBatch
        latest = (
            FeedBatch.objects.filter(
                tenant=self.tenant_id, feed_item=self.feed_item,
            )
            .order_by("-manufactured_at", "-created_at")
            .first()
        )
        if latest is None:
            return Decimal("0")
        return (Decimal(self.quantity_per_head_per_day) * latest.unit_cost).quantize(Decimal("0.01"))


class RationAssignment(TenantFKValidationMixin, models.Model):
    """
    Назначение рациона группе животных на период.

    head_count_override позволяет вручную указать количество голов
    (если в группе важна не общая численность, а какая-то её часть, например
    только лактирующие коровы).
    """

    tenant_fk_fields = ["ration", "housing_group"]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    ration = models.ForeignKey(
        Ration,
        on_delete=models.PROTECT,
        related_name="assignments",
        verbose_name="Рацион",
    )
    housing_group = models.ForeignKey(
        "core.HousingGroup",
        on_delete=models.PROTECT,
        related_name="ration_assignments",
        verbose_name="Группа",
    )
    start_date = models.DateField("Дата начала")
    end_date = models.DateField("Дата окончания", null=True, blank=True)
    head_count_override = models.PositiveIntegerField(
        "Поголовье (override)",
        null=True, blank=True,
        help_text="Если не задано — берём текущее число животных в группе.",
    )
    is_active = models.BooleanField("Активно", default=True)
    note = models.TextField("Примечание", blank=True)

    assigned_by = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="ration_assignments_made",
        verbose_name="Назначил",
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="ration_assignments",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = "Назначение рациона"
        verbose_name_plural = "Назначения рационов"
        ordering = ["-start_date"]
        indexes = [
            models.Index(
                fields=["tenant", "housing_group", "is_active"],
                name="rationassign_grp_act_idx",
            ),
        ]

    def __str__(self):
        return f"{self.ration} → {self.housing_group} с {self.start_date}"

    def clean(self):
        super().clean()
        if self.end_date and self.end_date < self.start_date:
            raise ValidationError({"end_date": "Дата окончания не может быть раньше даты начала."})

    def head_count(self) -> int:
        if self.head_count_override is not None:
            return self.head_count_override
        return self.housing_group.animals.filter(status="active").count()


class FeedingRecord(TenantFKValidationMixin, models.Model):
    """
    Фактическая выдача рациона (или его части).
    Связано с FeedStockMovement (массивом issue-движений) и RationAssignment.

    expected_cost — себестоимость по норме рациона × голов × дней.
    actual_cost   — суммарный total_cost из связанных FeedStockMovement.

    Деление на план/факт — основа отчёта "отклонение факта от плана".
    """

    tenant_fk_fields = ["ration_assignment", "housing_group"]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    ration_assignment = models.ForeignKey(
        RationAssignment,
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="feedings",
        verbose_name="Назначение рациона",
    )
    housing_group = models.ForeignKey(
        "core.HousingGroup",
        on_delete=models.PROTECT,
        related_name="feedings",
        verbose_name="Группа",
    )
    fed_at = models.DateField("Дата выдачи")
    head_count = models.PositiveIntegerField("Голов")
    expected_cost = models.DecimalField(
        "Плановая стоимость",
        max_digits=14, decimal_places=2,
        default=Decimal("0"),
    )
    actual_cost = models.DecimalField(
        "Фактическая стоимость",
        max_digits=14, decimal_places=2,
        default=Decimal("0"),
    )
    currency = models.CharField("Валюта", max_length=3, default="RUB")
    note = models.TextField("Примечание", blank=True)
    recorded_by = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="feedings_recorded",
        verbose_name="Записал",
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="feedings",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "Выдача рациона"
        verbose_name_plural = "Выдачи рационов"
        ordering = ["-fed_at", "-created_at"]
        indexes = [
            models.Index(fields=["tenant", "housing_group", "-fed_at"], name="feeding_grp_date_idx"),
        ]

    def __str__(self):
        return f"{self.housing_group} — {self.fed_at} ({self.head_count} гол.)"

    @property
    def variance(self) -> Decimal:
        """Положительная — перерасход, отрицательная — экономия."""
        return Decimal(self.actual_cost) - Decimal(self.expected_cost)
