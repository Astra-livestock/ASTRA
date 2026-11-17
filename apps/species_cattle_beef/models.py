from django.db import models
from django.utils.translation import gettext, gettext_lazy
from simple_history.models import HistoricalRecords

from apps.core.i18n import short_date
from apps.core.models import BaseEvent


class FeedingRecord(BaseEvent):
    """Запись кормления. Immutable."""

    feed_type = models.CharField(gettext_lazy("Тип корма"), max_length=100)
    amount_kg = models.DecimalField(gettext_lazy("Количество (кг)"), max_digits=8, decimal_places=2)
    cost = models.DecimalField(
        gettext_lazy("Стоимость (руб.)"), max_digits=10, decimal_places=2, null=True, blank=True,
    )

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = gettext_lazy("Кормление")
        verbose_name_plural = gettext_lazy("Кормления")

    def __str__(self):
        return gettext("{animal} — {feed} {amount} кг ({date})").format(
            animal=self.animal, feed=self.feed_type, amount=self.amount_kg, date=short_date(self.event_date))


class CarcassEvaluation(models.Model):
    """Оценка туши. Не событие — результат убоя."""

    import uuid

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    animal = models.ForeignKey(
        "core.Animal",
        on_delete=models.PROTECT,
        related_name="carcass_evaluations",
        verbose_name=gettext_lazy("Животное"),
    )
    evaluation_date = models.DateField(gettext_lazy("Дата оценки"))
    carcass_weight = models.DecimalField(gettext_lazy("Масса туши (кг)"), max_digits=8, decimal_places=2)
    dressing_pct = models.DecimalField(
        gettext_lazy("Убойный выход (%)"), max_digits=5, decimal_places=2, null=True, blank=True,
    )
    conformation = models.CharField(gettext_lazy("Конформация"), max_length=10, blank=True)
    fat_grade = models.CharField(gettext_lazy("Класс жирности"), max_length=10, blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="carcass_evaluations",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Оценка туши")
        verbose_name_plural = gettext_lazy("Оценки туш")
        ordering = ["-evaluation_date"]

    def __str__(self):
        return gettext("{animal} — {weight} кг ({date})").format(
            animal=self.animal, weight=self.carcass_weight, date=short_date(self.evaluation_date))
