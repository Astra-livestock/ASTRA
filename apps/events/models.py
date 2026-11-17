from django.db import models
from django.utils.translation import gettext, gettext_lazy
from simple_history.models import HistoricalRecords

from apps.core.i18n import short_date
from apps.core.models import BaseEvent


class WeighingRecord(BaseEvent):
    """Запись взвешивания."""

    tenant_fk_fields = ["animal"]

    weight = models.DecimalField(gettext_lazy("Вес (кг)"), max_digits=8, decimal_places=2)

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = gettext_lazy("Взвешивание")
        verbose_name_plural = gettext_lazy("Взвешивания")

    def __str__(self):
        return gettext("{animal} — {weight} кг ({date})").format(
            animal=self.animal, weight=self.weight, date=short_date(self.event_date))


class TransferRecord(BaseEvent):
    """Перемещение между группами."""

    tenant_fk_fields = ["animal", "from_group", "to_group"]

    from_group = models.ForeignKey(
        "core.HousingGroup",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="transfers_out",
        verbose_name=gettext_lazy("Из группы"),
    )
    to_group = models.ForeignKey(
        "core.HousingGroup",
        on_delete=models.PROTECT,
        related_name="transfers_in",
        verbose_name=gettext_lazy("В группу"),
    )

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = gettext_lazy("Перемещение")
        verbose_name_plural = gettext_lazy("Перемещения")

    def __str__(self):
        return f"{self.animal} → {self.to_group} ({self.event_date})"


class CullingDecision(BaseEvent):
    """Решение о выбраковке."""

    tenant_fk_fields = ["animal"]

    class CullingReason(models.TextChoices):
        AGE = "age", gettext_lazy("Возраст")
        HEALTH = "health", gettext_lazy("Здоровье")
        PRODUCTIVITY = "productivity", gettext_lazy("Продуктивность")
        BREEDING = "breeding", gettext_lazy("Племенная выбраковка")
        OTHER = "other", gettext_lazy("Другое")

    reason = models.CharField(
        gettext_lazy("Причина выбраковки"),
        max_length=20,
        choices=CullingReason.choices,
    )
    details = models.TextField(gettext_lazy("Подробности"), blank=True)

    history = HistoricalRecords()

    previous_status = models.CharField(
        gettext_lazy("Статус до выбраковки"),
        max_length=20,
        blank=True,
        help_text=gettext_lazy("Восстанавливается при отмене выбраковки (болен/карантин и т.п.)"),
    )

    class Meta(BaseEvent.Meta):
        verbose_name = gettext_lazy("Выбраковка")
        verbose_name_plural = gettext_lazy("Выбраковки")

    def save(self, *args, **kwargs):
        # запоминаем статус до выбраковки — отмена вернёт именно его
        if self._state.adding and not self.previous_status and self.animal_id:
            from apps.core.models import Animal

            status = Animal.objects.filter(pk=self.animal_id).values_list("status", flat=True).first()
            if status and status != Animal.Status.CULLED:
                self.previous_status = status
        super().save(*args, **kwargs)

    def __str__(self):
        return gettext("{animal} — выбраковка ({date})").format(
            animal=self.animal, date=short_date(self.event_date))
