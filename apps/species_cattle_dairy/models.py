from django.db import models
from simple_history.models import HistoricalRecords

from apps.core.models import BaseEvent


class MilkRecord(BaseEvent):
    """Запись надоя (§4.4). Immutable."""

    yield_morning = models.DecimalField(
        "Утренний надой (л)", max_digits=6, decimal_places=2, null=True, blank=True,
    )
    yield_evening = models.DecimalField(
        "Вечерний надой (л)", max_digits=6, decimal_places=2, null=True, blank=True,
    )
    yield_total = models.DecimalField("Суточный надой (л)", max_digits=7, decimal_places=2)
    fat_pct = models.DecimalField(
        "Жирность (%)", max_digits=4, decimal_places=2, null=True, blank=True,
    )
    protein_pct = models.DecimalField(
        "Белок (%)", max_digits=4, decimal_places=2, null=True, blank=True,
    )

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = "Надой"
        verbose_name_plural = "Надои"

    def __str__(self):
        return f"{self.animal} — {self.yield_total} л ({self.event_date})"


class LactationCurve(models.Model):
    """Лактационная кривая (§4.4). Не событие — вычисляемая сущность."""

    import uuid

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    animal = models.ForeignKey(
        "core.Animal",
        on_delete=models.PROTECT,
        related_name="lactation_curves",
        verbose_name="Животное",
    )
    lactation_number = models.PositiveSmallIntegerField("Номер лактации")
    peak_yield = models.DecimalField(
        "Пиковый надой (л)", max_digits=7, decimal_places=2, null=True, blank=True,
    )
    days_in_milk = models.PositiveIntegerField("Дней в молоке", null=True, blank=True)
    dry_off_date = models.DateField("Дата запуска", null=True, blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="lactation_curves",
        verbose_name="Хозяйство",
    )

    class Meta:
        verbose_name = "Лактационная кривая"
        verbose_name_plural = "Лактационные кривые"
        ordering = ["animal", "lactation_number"]

    def __str__(self):
        return f"{self.animal} — лактация #{self.lactation_number}"


class InseminationRecord(BaseEvent):
    """Запись осеменения (§4.4)."""

    class Method(models.TextChoices):
        AI = "ai", "Искусственное"
        NATURAL = "natural", "Естественное"

    bull = models.ForeignKey(
        "core.Animal",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="inseminations_as_bull",
        verbose_name="Бык",
    )
    method = models.CharField("Метод", max_length=10, choices=Method.choices)
    result = models.CharField("Результат", max_length=50, blank=True)

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = "Осеменение"
        verbose_name_plural = "Осеменения"

    def __str__(self):
        return f"{self.animal} — {self.get_method_display()} ({self.event_date})"
