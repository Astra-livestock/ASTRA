import uuid

from django.db import models
from simple_history.models import HistoricalRecords

from apps.core.models import BaseEvent


class EquinePassport(models.Model):
    """Паспорт лошади (§4.4). Не событие."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    animal = models.OneToOneField(
        "core.Animal",
        on_delete=models.PROTECT,
        related_name="equine_passport",
        verbose_name="Животное",
    )
    fei_id = models.CharField("FEI ID", max_length=50, blank=True)
    microchip = models.CharField("Микрочип", max_length=50, blank=True)
    color = models.CharField("Масть", max_length=100, blank=True)
    markings = models.TextField("Приметы", blank=True)
    passport_country = models.CharField("Страна паспорта", max_length=50, blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="equine_passports",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Паспорт лошади"
        verbose_name_plural = "Паспорта лошадей"

    def __str__(self):
        return f"Паспорт {self.animal}"


class HoofCareRecord(BaseEvent):
    """Запись ковки/расчистки (§4.4)."""

    farrier = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="hoof_cares",
        verbose_name="Кузнец",
    )
    treatment_type = models.CharField("Тип обработки", max_length=100)
    notes = models.TextField("Заметки", blank=True)

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = "Ковка/Расчистка"
        verbose_name_plural = "Ковки/Расчистки"

    def __str__(self):
        return f"{self.animal} — {self.treatment_type} ({self.event_date})"


class TrainingRecord(BaseEvent):
    """Запись тренировки (§4.4)."""

    discipline = models.CharField("Дисциплина", max_length=100)
    session_duration_min = models.PositiveIntegerField("Длительность (мин)")
    class Intensity(models.TextChoices):
        LOW = "low", "Низкая"
        MEDIUM = "medium", "Средняя"
        HIGH = "high", "Высокая"

    intensity = models.CharField("Интенсивность", max_length=20, choices=Intensity.choices,
                                 default=Intensity.MEDIUM)
    trainer = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="trainings",
        verbose_name="Тренер",
    )

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = "Тренировка"
        verbose_name_plural = "Тренировки"

    def __str__(self):
        return f"{self.animal} — {self.discipline} ({self.event_date})"
