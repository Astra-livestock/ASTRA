import uuid

from django.db import models
from django.utils.translation import gettext, gettext_lazy
from simple_history.models import HistoricalRecords

from apps.core.models import BaseEvent


class EquinePassport(models.Model):
    """Паспорт лошади. Не событие."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    animal = models.OneToOneField(
        "core.Animal",
        on_delete=models.PROTECT,
        related_name="equine_passport",
        verbose_name=gettext_lazy("Животное"),
    )
    fei_id = models.CharField("FEI ID", max_length=50, blank=True)
    microchip = models.CharField(gettext_lazy("Микрочип"), max_length=50, blank=True)
    color = models.CharField(gettext_lazy("Масть"), max_length=100, blank=True)
    markings = models.TextField(gettext_lazy("Приметы"), blank=True)
    passport_country = models.CharField(gettext_lazy("Страна паспорта"), max_length=50, blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="equine_passports",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = gettext_lazy("Паспорт лошади")
        verbose_name_plural = gettext_lazy("Паспорта лошадей")

    def __str__(self):
        return gettext("Паспорт: {animal}").format(animal=self.animal)


class HoofCareRecord(BaseEvent):
    """Запись ковки/расчистки."""

    farrier = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="hoof_cares",
        verbose_name=gettext_lazy("Кузнец"),
    )
    treatment_type = models.CharField(gettext_lazy("Тип обработки"), max_length=100)
    notes = models.TextField(gettext_lazy("Заметки"), blank=True)

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = gettext_lazy("Ковка/Расчистка")
        verbose_name_plural = gettext_lazy("Ковки/Расчистки")

    def __str__(self):
        return f"{self.animal} — {self.treatment_type} ({self.event_date})"


class TrainingRecord(BaseEvent):
    """Запись тренировки."""

    discipline = models.CharField(gettext_lazy("Дисциплина"), max_length=100)
    session_duration_min = models.PositiveIntegerField(gettext_lazy("Длительность (мин)"))
    class Intensity(models.TextChoices):
        LOW = "low", gettext_lazy("Низкая")
        MEDIUM = "medium", gettext_lazy("Средняя")
        HIGH = "high", gettext_lazy("Высокая")

    intensity = models.CharField(gettext_lazy("Интенсивность"), max_length=20, choices=Intensity.choices,
                                 default=Intensity.MEDIUM)
    trainer = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="trainings",
        verbose_name=gettext_lazy("Тренер"),
    )

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = gettext_lazy("Тренировка")
        verbose_name_plural = gettext_lazy("Тренировки")

    def __str__(self):
        return f"{self.animal} — {self.discipline} ({self.event_date})"
