from django.db import models
from django.utils.translation import gettext, gettext_lazy
from simple_history.models import HistoricalRecords

from apps.core.i18n import short_date
from apps.core.models import BaseEvent


class ReproductionEvent(BaseEvent):
    """Репродуктивное событие МРС."""

    class EventType(models.TextChoices):
        MATING = "mating", gettext_lazy("Случка")
        PREGNANCY_CHECK = "pregnancy_check", gettext_lazy("Проверка стельности")
        LAMBING = "lambing", gettext_lazy("Окот")

    event_type = models.CharField(
        gettext_lazy("Тип события"),
        max_length=20,
        choices=EventType.choices,
    )
    partner = models.ForeignKey(
        "core.Animal",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reproduction_as_partner",
        verbose_name=gettext_lazy("Партнёр"),
    )
    offspring_count = models.PositiveSmallIntegerField(gettext_lazy("Количество потомства"), default=0)
    offspring_alive = models.PositiveSmallIntegerField(gettext_lazy("Живых потомков"), default=0)

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = gettext_lazy("Репродуктивное событие")
        verbose_name_plural = gettext_lazy("Репродуктивные события")

    def __str__(self):
        return f"{self.animal} — {self.get_event_type_display()} ({self.event_date})"


class ShearingRecord(BaseEvent):
    """Запись стрижки. Immutable."""

    wool_weight_kg = models.DecimalField(gettext_lazy("Вес шерсти (кг)"), max_digits=6, decimal_places=2)
    wool_quality = models.CharField(gettext_lazy("Качество шерсти"), max_length=50, blank=True)
    class Season(models.TextChoices):
        SPRING = "spring", gettext_lazy("Весна")
        AUTUMN = "autumn", gettext_lazy("Осень")

    season = models.CharField(gettext_lazy("Сезон"), max_length=20, choices=Season.choices)

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = gettext_lazy("Стрижка")
        verbose_name_plural = gettext_lazy("Стрижки")

    def __str__(self):
        return gettext("{animal} — {weight} кг шерсти ({date})").format(
            animal=self.animal, weight=self.wool_weight_kg, date=short_date(self.event_date))


class BoniteringResult(BaseEvent):
    """Результат бонитировки МРС."""

    class_code = models.CharField(gettext_lazy("Класс"), max_length=20)
    exterior_score = models.PositiveSmallIntegerField(gettext_lazy("Экстерьер (балл)"), null=True, blank=True)
    wool_score = models.PositiveSmallIntegerField(gettext_lazy("Шерсть (балл)"), null=True, blank=True)
    body_score = models.PositiveSmallIntegerField(gettext_lazy("Телосложение (балл)"), null=True, blank=True)
    boniteer = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="boniterings",
        verbose_name=gettext_lazy("Бонитёр"),
    )

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = gettext_lazy("Бонитировка")
        verbose_name_plural = gettext_lazy("Бонитировки")

    def __str__(self):
        return gettext("{animal} — класс {grade} ({date})").format(
            animal=self.animal, grade=self.class_code, date=short_date(self.event_date))
