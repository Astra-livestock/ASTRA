from django.db import models
from simple_history.models import HistoricalRecords

from apps.core.models import BaseEvent


class FeedingRecord(BaseEvent):
    """Запись кормления (§4.4). Immutable."""

    feed_type = models.CharField("Тип корма", max_length=100)
    amount_kg = models.DecimalField("Количество (кг)", max_digits=8, decimal_places=2)
    cost = models.DecimalField(
        "Стоимость (руб.)", max_digits=10, decimal_places=2, null=True, blank=True,
    )

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = "Кормление"
        verbose_name_plural = "Кормления"

    def __str__(self):
        return f"{self.animal} — {self.feed_type} {self.amount_kg} кг ({self.event_date})"


class CarcassEvaluation(models.Model):
    """Оценка туши (§4.4). Не событие — результат убоя."""

    import uuid

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    animal = models.ForeignKey(
        "core.Animal",
        on_delete=models.PROTECT,
        related_name="carcass_evaluations",
        verbose_name="Животное",
    )
    evaluation_date = models.DateField("Дата оценки")
    carcass_weight = models.DecimalField("Масса туши (кг)", max_digits=8, decimal_places=2)
    dressing_pct = models.DecimalField(
        "Убойный выход (%)", max_digits=5, decimal_places=2, null=True, blank=True,
    )
    conformation = models.CharField("Конформация", max_length=10, blank=True)
    fat_grade = models.CharField("Класс жирности", max_length=10, blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="carcass_evaluations",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Оценка туши"
        verbose_name_plural = "Оценки туш"
        ordering = ["-evaluation_date"]

    def __str__(self):
        return f"{self.animal} — {self.carcass_weight} кг ({self.evaluation_date})"
