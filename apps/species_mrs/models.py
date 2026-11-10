from django.db import models
from simple_history.models import HistoricalRecords

from apps.core.models import BaseEvent


class ReproductionEvent(BaseEvent):
    """Репродуктивное событие МРС (§4.4)."""

    class EventType(models.TextChoices):
        MATING = "mating", "Случка"
        PREGNANCY_CHECK = "pregnancy_check", "Проверка стельности"
        LAMBING = "lambing", "Окот"

    event_type = models.CharField(
        "Тип события",
        max_length=20,
        choices=EventType.choices,
    )
    partner = models.ForeignKey(
        "core.Animal",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reproduction_as_partner",
        verbose_name="Партнёр",
    )
    offspring_count = models.PositiveSmallIntegerField("Количество потомства", default=0)
    offspring_alive = models.PositiveSmallIntegerField("Живых потомков", default=0)

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = "Репродуктивное событие"
        verbose_name_plural = "Репродуктивные события"

    def __str__(self):
        return f"{self.animal} — {self.get_event_type_display()} ({self.event_date})"


class ShearingRecord(BaseEvent):
    """Запись стрижки (§4.4). Immutable."""

    wool_weight_kg = models.DecimalField("Вес шерсти (кг)", max_digits=6, decimal_places=2)
    wool_quality = models.CharField("Качество шерсти", max_length=50, blank=True)
    class Season(models.TextChoices):
        SPRING = "spring", "Весна"
        AUTUMN = "autumn", "Осень"

    season = models.CharField("Сезон", max_length=20, choices=Season.choices)

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = "Стрижка"
        verbose_name_plural = "Стрижки"

    def __str__(self):
        return f"{self.animal} — {self.wool_weight_kg} кг ({self.event_date})"


class BoniteringResult(BaseEvent):
    """Результат бонитировки МРС (§4.4)."""

    class_code = models.CharField("Класс", max_length=20)
    exterior_score = models.PositiveSmallIntegerField("Экстерьер (балл)", null=True, blank=True)
    wool_score = models.PositiveSmallIntegerField("Шерсть (балл)", null=True, blank=True)
    body_score = models.PositiveSmallIntegerField("Телосложение (балл)", null=True, blank=True)
    boniteer = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="boniterings",
        verbose_name="Бонитёр",
    )

    history = HistoricalRecords()

    class Meta(BaseEvent.Meta):
        verbose_name = "Бонитировка"
        verbose_name_plural = "Бонитировки"

    def __str__(self):
        return f"{self.animal} — класс {self.class_code} ({self.event_date})"
