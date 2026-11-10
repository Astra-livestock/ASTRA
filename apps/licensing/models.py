import uuid

from django.db import models
from django.utils import timezone


class License(models.Model):
    """
    Единственный источник прав клиента (§3.1, §13.1).
    Один tenant — одна лицензия.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.OneToOneField(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="license",
        verbose_name="Хозяйство",
    )
    key = models.CharField("Лицензионный ключ", max_length=512, unique=True)
    features = models.JSONField(
        "Разрешённые модули",
        default=list,
        help_text='Что клиент оплатил: ["core", "species_mrs", "iot"]',
    )
    class Tier(models.TextChoices):
        BASE = "base", "Базовый"
        PROFESSIONAL = "professional", "Профессиональный"
        PREMIUM = "premium", "Премиум"

    tier = models.CharField("Тариф", max_length=20, choices=Tier.choices, default=Tier.BASE)
    is_active = models.BooleanField("Активна", default=True)
    expires_at = models.DateTimeField("Дата истечения")
    last_checked_at = models.DateTimeField("Последняя проверка", null=True, blank=True)
    min_version = models.CharField(
        "Минимальная версия",
        max_length=20,
        blank=True,
        help_text="Семантическая версия: 0.1.0",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Лицензия"
        verbose_name_plural = "Лицензии"

    def __str__(self):
        return f"License {self.tier} — {self.tenant.name}"

    @property
    def is_expired(self):
        return timezone.now() > self.expires_at

    @property
    def is_valid(self):
        return self.is_active and not self.is_expired


class TokenBlacklist(models.Model):
    """
    Немедленный отзыв support/temp_admin JWT (§5.3).
    Проверяется через Redis кеш при каждом запросе.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    jti = models.UUIDField("JWT ID", unique=True)
    class TokenType(models.TextChoices):
        SUPPORT = "support", "Support"
        TEMP_ADMIN = "temp_admin", "Temp Admin"
        EMERGENCY = "emergency", "Emergency"
        USER = "user", "Пользовательский (выход)"

    token_type = models.CharField("Тип токена", max_length=20, choices=TokenType.choices)
    revoked_by = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        verbose_name="Отозвал",
    )
    revoked_at = models.DateTimeField("Время отзыва", auto_now_add=True)
    expires_at = models.DateTimeField("Истекает", help_text="Для автоочистки")
    reason = models.TextField("Причина", blank=True)

    class Meta:
        verbose_name = "Отозванный токен"
        verbose_name_plural = "Отозванные токены"

    def __str__(self):
        return f"{self.token_type} jti={self.jti}"
