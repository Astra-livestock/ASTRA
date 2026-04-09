from django.core.exceptions import ValidationError
from django.db import models
from simple_history.models import HistoricalRecords

from apps.core.models import BaseEvent


class WeighingRecord(BaseEvent):
    """Запись взвешивания (§4.2, §4.3)."""

    weight = models.DecimalField("Вес (кг)", max_digits=8, decimal_places=2)

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = "Взвешивание"
        verbose_name_plural = "Взвешивания"

    def __str__(self):
        return f"{self.animal} — {self.weight} кг ({self.event_date})"


class TransferRecord(BaseEvent):
    """Перемещение между группами (§4.2)."""

    from_group = models.ForeignKey(
        "core.HousingGroup",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="transfers_out",
        verbose_name="Из группы",
    )
    to_group = models.ForeignKey(
        "core.HousingGroup",
        on_delete=models.PROTECT,
        related_name="transfers_in",
        verbose_name="В группу",
    )

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = "Перемещение"
        verbose_name_plural = "Перемещения"

    def __str__(self):
        return f"{self.animal} → {self.to_group} ({self.event_date})"

    def clean(self):
        super().clean()
        if self.tenant_id and self.to_group_id:
            if hasattr(self.to_group, "tenant_id") and self.to_group.tenant_id != self.tenant_id:
                raise ValidationError({"to_group": "Группа принадлежит другому хозяйству."})
        if self.tenant_id and self.from_group_id and self.from_group:
            if hasattr(self.from_group, "tenant_id") and self.from_group.tenant_id != self.tenant_id:
                raise ValidationError({"from_group": "Группа принадлежит другому хозяйству."})


class CullingDecision(BaseEvent):
    """Решение о выбраковке (§4.2)."""

    class CullingReason(models.TextChoices):
        AGE = "age", "Возраст"
        HEALTH = "health", "Здоровье"
        PRODUCTIVITY = "productivity", "Продуктивность"
        BREEDING = "breeding", "Племенная выбраковка"
        OTHER = "other", "Другое"

    reason = models.CharField(
        "Причина выбраковки",
        max_length=20,
        choices=CullingReason.choices,
    )
    details = models.TextField("Подробности", blank=True)

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = "Выбраковка"
        verbose_name_plural = "Выбраковки"

    def __str__(self):
        return f"{self.animal} — выбраковка ({self.event_date})"
