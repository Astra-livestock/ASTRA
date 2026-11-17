from django.db import models
from django.utils.translation import gettext, gettext_lazy
from simple_history.models import HistoricalRecords

from apps.core.i18n import short_date
from apps.core.models import BaseEvent


class MilkRecord(BaseEvent):
    """Запись надоя. Immutable."""

    yield_morning = models.DecimalField(
        gettext_lazy("Утренний надой (л)"), max_digits=6, decimal_places=2, null=True, blank=True,
    )
    yield_evening = models.DecimalField(
        gettext_lazy("Вечерний надой (л)"), max_digits=6, decimal_places=2, null=True, blank=True,
    )
    yield_total = models.DecimalField(gettext_lazy("Суточный надой (л)"), max_digits=7, decimal_places=2)
    fat_pct = models.DecimalField(
        gettext_lazy("Жирность (%)"), max_digits=4, decimal_places=2, null=True, blank=True,
    )
    protein_pct = models.DecimalField(
        gettext_lazy("Белок (%)"), max_digits=4, decimal_places=2, null=True, blank=True,
    )

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = gettext_lazy("Надой")
        verbose_name_plural = gettext_lazy("Надои")

    def __str__(self):
        return gettext("{animal} — {volume} л ({date})").format(
            animal=self.animal, volume=self.yield_total, date=short_date(self.event_date))


class LactationCurve(models.Model):
    """Лактационная кривая. Не событие — вычисляемая сущность."""

    import uuid

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    animal = models.ForeignKey(
        "core.Animal",
        on_delete=models.PROTECT,
        related_name="lactation_curves",
        verbose_name=gettext_lazy("Животное"),
    )
    lactation_number = models.PositiveSmallIntegerField(gettext_lazy("Номер лактации"))
    peak_yield = models.DecimalField(
        gettext_lazy("Пиковый надой (л)"), max_digits=7, decimal_places=2, null=True, blank=True,
    )
    days_in_milk = models.PositiveIntegerField(gettext_lazy("Дней в молоке"), null=True, blank=True)
    dry_off_date = models.DateField(gettext_lazy("Дата запуска"), null=True, blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="lactation_curves",
        verbose_name=gettext_lazy("Хозяйство"),
    )

    class Meta:
        verbose_name = gettext_lazy("Лактационная кривая")
        verbose_name_plural = gettext_lazy("Лактационные кривые")
        ordering = ["animal", "lactation_number"]

    def __str__(self):
        return gettext("{animal} — лактация № {number}").format(animal=self.animal, number=self.lactation_number)


class InseminationRecord(BaseEvent):
    """Запись осеменения."""

    class Method(models.TextChoices):
        AI = "ai", gettext_lazy("Искусственное")
        NATURAL = "natural", gettext_lazy("Естественное")

    bull = models.ForeignKey(
        "core.Animal",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="inseminations_as_bull",
        verbose_name=gettext_lazy("Бык"),
    )
    method = models.CharField(gettext_lazy("Метод"), max_length=10, choices=Method.choices)
    result = models.CharField(gettext_lazy("Результат"), max_length=50, blank=True)

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = gettext_lazy("Осеменение")
        verbose_name_plural = gettext_lazy("Осеменения")

    def __str__(self):
        return f"{self.animal} — {self.get_method_display()} ({short_date(self.event_date)})"
