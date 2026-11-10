from django.db import models
from simple_history.models import HistoricalRecords

from apps.core.mixins import TenantFKValidationMixin
from apps.core.models import BaseEvent


class WeighingRecord(TenantFKValidationMixin, BaseEvent):
    """Запись взвешивания (§4.2, §4.3)."""

    tenant_fk_fields = ["animal"]

    weight = models.DecimalField("Вес (кг)", max_digits=8, decimal_places=2)

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = "Взвешивание"
        verbose_name_plural = "Взвешивания"

    def __str__(self):
        return f"{self.animal} — {self.weight} кг ({self.event_date})"


class TransferRecord(TenantFKValidationMixin, BaseEvent):
    """Перемещение между группами (§4.2)."""

    tenant_fk_fields = ["animal", "from_group", "to_group"]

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


class CullingDecision(TenantFKValidationMixin, BaseEvent):
    """Решение о выбраковке (§4.2)."""

    tenant_fk_fields = ["animal"]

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

    previous_status = models.CharField(
        "Статус до выбраковки",
        max_length=20,
        blank=True,
        help_text="Восстанавливается при отмене выбраковки (болен/карантин и т.п.)",
    )

    class Meta(BaseEvent.Meta):
        verbose_name = "Выбраковка"
        verbose_name_plural = "Выбраковки"

    def save(self, *args, **kwargs):
        # запоминаем статус до выбраковки — отмена вернёт именно его (M-2)
        if self._state.adding and not self.previous_status and self.animal_id:
            from apps.core.models import Animal

            status = Animal.objects.filter(pk=self.animal_id).values_list("status", flat=True).first()
            if status and status != Animal.Status.CULLED:
                self.previous_status = status
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.animal} — выбраковка ({self.event_date})"
