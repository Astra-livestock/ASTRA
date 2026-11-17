"""
Рационы кормления.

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
from django.utils import formats
from django.utils.translation import gettext, gettext_lazy
from simple_history.models import HistoricalRecords

from apps.core.mixins import TenantFKValidationMixin


class Ration(models.Model):
    """
    Рацион — рецепт суточного кормления для группы животных.

    target_species опционален: рацион может подходить нескольким видам.
    target_status — продуктивная стадия (растущие, лактирующие, сухостой и т.д.).
    """

    class TargetStatus(models.TextChoices):
        GROWING = "growing", gettext_lazy("Растущие")
        LACTATING = "lactating", gettext_lazy("Лактирующие")
        DRY = "dry", gettext_lazy("Сухостой")
        BREEDING = "breeding", gettext_lazy("Племенные")
        FATTENING = "fattening", gettext_lazy("Откорм")
        MAINTENANCE = "maintenance", gettext_lazy("Поддержание")
        OTHER = "other", gettext_lazy("Другое")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(gettext_lazy("Название"), max_length=200)
    target_species = models.ForeignKey(
        "core.Species",
        null=True, blank=True,
        on_delete=models.PROTECT,
        related_name="rations",
        verbose_name=gettext_lazy("Целевой вид"),
    )
    target_status = models.CharField(
        gettext_lazy("Стадия продуктивности"),
        max_length=20,
        choices=TargetStatus.choices,
        default=TargetStatus.MAINTENANCE,
    )
    description = models.TextField(gettext_lazy("Описание / комментарий"), blank=True)
    is_active = models.BooleanField(gettext_lazy("Активен"), default=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="rations",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = gettext_lazy("Рацион")
        verbose_name_plural = gettext_lazy("Рационы")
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
        verbose_name=gettext_lazy("Рацион"),
    )
    feed_item = models.ForeignKey(
        "feed.FeedItem",
        on_delete=models.PROTECT,
        related_name="ration_lines",
        verbose_name=gettext_lazy("Корм"),
    )
    quantity_per_head_per_day = models.DecimalField(
        gettext_lazy("Норма на голову в день"),
        max_digits=12, decimal_places=3,
    )
    unit = models.CharField(
        gettext_lazy("Единица измерения"),
        max_length=10,
        default="kg",
    )
    note = models.CharField(gettext_lazy("Примечание"), max_length=200, blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="ration_lines",
        verbose_name=gettext_lazy("Хозяйство"),
    )

    class Meta:
        verbose_name = gettext_lazy("Строка рациона")
        verbose_name_plural = gettext_lazy("Строки рационов")
        ordering = ["ration", "feed_item__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["ration", "feed_item"],
                name="rationline_unique_ration_item",
            ),
        ]

    def __str__(self):
        return f"{self.ration.name}: {self.feed_item.name} × {self.quantity_per_head_per_day} {self.unit}"

    @property
    def unit_short(self) -> str:
        from apps.feed.models import unit_short

        return unit_short(self.unit)

    def clean(self):
        super().clean()
        if self.quantity_per_head_per_day is not None and self.quantity_per_head_per_day < 0:
            raise ValidationError({"quantity_per_head_per_day": gettext("Норма не может быть отрицательной.")})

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
        verbose_name=gettext_lazy("Рацион"),
    )
    housing_group = models.ForeignKey(
        "core.HousingGroup",
        on_delete=models.PROTECT,
        related_name="ration_assignments",
        verbose_name=gettext_lazy("Группа"),
    )
    start_date = models.DateField(gettext_lazy("Дата начала"))
    end_date = models.DateField(gettext_lazy("Дата окончания"), null=True, blank=True)
    head_count_override = models.PositiveIntegerField(
        gettext_lazy("Поголовье (вручную)"),
        null=True, blank=True,
        help_text=gettext_lazy("Если не задано — берём текущее число животных в группе."),
    )
    is_active = models.BooleanField(gettext_lazy("Активно"), default=True)
    note = models.TextField(gettext_lazy("Примечание"), blank=True)

    assigned_by = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="ration_assignments_made",
        verbose_name=gettext_lazy("Назначил"),
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="ration_assignments",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = gettext_lazy("Назначение рациона")
        verbose_name_plural = gettext_lazy("Назначения рационов")
        ordering = ["-start_date"]
        indexes = [
            models.Index(
                fields=["tenant", "housing_group", "is_active"],
                name="rationassign_grp_act_idx",
            ),
        ]

    def __str__(self):
        return gettext("{ration} → {group} с {date}").format(
            ration=self.ration, group=self.housing_group,
            date=formats.date_format(self.start_date, "SHORT_DATE_FORMAT"))

    def clean(self):
        super().clean()
        if self.end_date and self.end_date < self.start_date:
            raise ValidationError({"end_date": gettext("Дата окончания не может быть раньше даты начала.")})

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
        verbose_name=gettext_lazy("Назначение рациона"),
    )
    housing_group = models.ForeignKey(
        "core.HousingGroup",
        on_delete=models.PROTECT,
        related_name="feedings",
        verbose_name=gettext_lazy("Группа"),
    )
    fed_at = models.DateField(gettext_lazy("Дата выдачи"))
    head_count = models.PositiveIntegerField(gettext_lazy("Голов"))
    expected_cost = models.DecimalField(
        gettext_lazy("Плановая стоимость"),
        max_digits=14, decimal_places=2,
        default=Decimal("0"),
    )
    actual_cost = models.DecimalField(
        gettext_lazy("Фактическая стоимость"),
        max_digits=14, decimal_places=2,
        default=Decimal("0"),
    )
    currency = models.CharField(gettext_lazy("Валюта"), max_length=3, default="RUB")
    note = models.TextField(gettext_lazy("Примечание"), blank=True)
    recorded_by = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="feedings_recorded",
        verbose_name=gettext_lazy("Записал"),
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="feedings",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = gettext_lazy("Выдача рациона")
        verbose_name_plural = gettext_lazy("Выдачи рационов")
        ordering = ["-fed_at", "-created_at"]
        indexes = [
            models.Index(fields=["tenant", "housing_group", "-fed_at"], name="feeding_grp_date_idx"),
        ]

    def __str__(self):
        return gettext("{group} — {date} ({count} гол.)").format(
            group=self.housing_group, date=formats.date_format(self.fed_at, "SHORT_DATE_FORMAT"),
            count=self.head_count)
