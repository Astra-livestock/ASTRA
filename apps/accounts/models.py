import uuid

from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin
from django.db import models
from django.utils import timezone

from .managers import UserManager


class Tenant(models.Model):
    """Хозяйство. Один сервер = один tenant (Фазы 0-5)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField("Название хозяйства", max_length=255)
    species_modules = models.JSONField(
        "Включённые видовые модули",
        default=list,
        help_text='Список модулей, включённых админом: ["species_mrs", "species_cattle_dairy"]',
    )
    is_active = models.BooleanField("Активен", default=True)
    maintenance_mode = models.BooleanField(
        "Режим обслуживания",
        default=False,
        help_text="При True все write-запросы возвращают 503",
    )
    # --- Страновой профиль: валюта, выгрузки в гос-системы СНГ, форматы (модули finance и cis) ---
    country_code = models.CharField(
        "Код страны",
        max_length=2,
        choices=[
            ("RU", "Россия"),
            ("KZ", "Казахстан"),
            ("BY", "Беларусь"),
            ("UZ", "Узбекистан"),
            ("KG", "Кыргызстан"),
        ],
        default="RU",
        help_text="ISO 3166-1 alpha-2: валюта, государственная система учёта, формат идентификаторов.",
    )
    default_currency = models.CharField("Валюта", max_length=3, default="RUB",
                                        help_text="ISO 4217 (RUB, KZT, BYN, UZS, KGS).")
    locale = models.CharField("Локаль интерфейса", max_length=10, default="ru-RU",
                              help_text="BCP 47, например ru-RU, ru-KZ, kk-KZ, be-BY.")
    weight_unit = models.CharField("Единица массы", max_length=10,
                                   choices=[("kg", "Килограммы"), ("lb", "Фунты")], default="kg")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Хозяйство"
        verbose_name_plural = "Хозяйства"

    def __str__(self):
        return self.name


class User(AbstractBaseUser, PermissionsMixin):
    """Пользователь с UUID PK и 6 ролями (§5.1)."""

    class Role(models.TextChoices):
        ADMIN = "admin", "Администратор"
        OWNER = "owner", "Владелец"
        VET = "vet", "Ветеринар"
        ZOOTECH = "zootech", "Зоотехник"
        ACCOUNTANT = "accountant", "Бухгалтер"
        VIEWER = "viewer", "Наблюдатель"
        SUPPORT = "support", "Поддержка"
        TEMP_ADMIN = "temp_admin", "Временный администратор"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField("Email", unique=True)
    first_name = models.CharField("Имя", max_length=150, blank=True)
    last_name = models.CharField("Фамилия", max_length=150, blank=True)
    role = models.CharField("Роль", max_length=20, choices=Role.choices, default=Role.VIEWER)
    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.PROTECT,
        related_name="users",
        verbose_name="Хозяйство",
        null=True,
        blank=True,
    )
    is_active = models.BooleanField("Активен", default=True)
    is_staff = models.BooleanField("Доступ к админке", default=False)
    last_login = models.DateTimeField("Последний вход", null=True, blank=True)
    date_joined = models.DateTimeField("Дата регистрации", default=timezone.now)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    class Meta:
        verbose_name = "Пользователь"
        verbose_name_plural = "Пользователи"
        ordering = ["email"]

    def __str__(self):
        return self.email

    @property
    def is_temporary_role(self):
        return self.role in (self.Role.SUPPORT, self.Role.TEMP_ADMIN)


class UserActionLog(models.Model):
    """Immutable аудит-лог всех значимых действий (§12.4)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name="action_logs",
        verbose_name="Пользователь",
    )
    action = models.CharField("Действие", max_length=255)
    object_type = models.CharField("Тип объекта", max_length=100, blank=True)
    object_id = models.UUIDField("ID объекта", null=True, blank=True)
    ip_address = models.GenericIPAddressField("IP-адрес", null=True, blank=True)
    user_agent = models.TextField("User-Agent", blank=True)
    is_support = models.BooleanField("Действие от support", default=False)
    metadata = models.JSONField("Доп. данные", default=dict, blank=True)
    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.PROTECT,
        related_name="action_logs",
        verbose_name="Хозяйство",
        null=True,
        blank=True,
    )
    timestamp = models.DateTimeField("Время", auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "Лог действий"
        verbose_name_plural = "Логи действий"
        ordering = ["-timestamp"]
        # Immutable: no update/delete permissions by convention,
        # enforced at service layer

    def __str__(self):
        return f"{self.user} — {self.action} — {self.timestamp}"

    def save(self, *args, **kwargs):
        if self.pk and UserActionLog.objects.filter(pk=self.pk).exists():
            raise ValueError("UserActionLog is immutable — updates are not allowed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("UserActionLog is immutable — deletion is not allowed.")
