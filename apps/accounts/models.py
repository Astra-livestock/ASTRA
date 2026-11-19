import uuid

from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy

from apps.core.i18n import short_datetime

from .managers import UserManager


class Tenant(models.Model):
    """Хозяйство. Один сервер = один tenant (Фазы 0-5)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(gettext_lazy("Название хозяйства"), max_length=255)
    species_modules = models.JSONField(
        gettext_lazy("Включённые видовые модули"),
        default=list,
        help_text=gettext_lazy('Список модулей, включённых админом: ["species_mrs", "species_cattle_dairy"]'),
    )
    is_active = models.BooleanField(gettext_lazy("Активен"), default=True)
    maintenance_mode = models.BooleanField(
        gettext_lazy("Режим обслуживания"),
        default=False,
        help_text=gettext_lazy("Если включено, все запросы на изменение получают ответ 503"),
    )
    require_independent_count_review = models.BooleanField(
        gettext_lazy("Подсчёт камерой проверяет другой сотрудник"),
        default=False,
        help_text=gettext_lazy(
            "Если включено, подтвердить, исправить или отклонить результат подсчёта "
            "может только сотрудник, который не запускал эту сессию."
        ),
    )
    # --- Страновой профиль: валюта, выгрузки в гос-системы СНГ, форматы (модули finance и cis) ---
    country_code = models.CharField(
        gettext_lazy("Код страны"),
        max_length=2,
        choices=[
            ("RU", gettext_lazy("Россия")),
            ("KZ", gettext_lazy("Казахстан")),
            ("BY", gettext_lazy("Беларусь")),
            ("UZ", gettext_lazy("Узбекистан")),
            ("KG", gettext_lazy("Кыргызстан")),
        ],
        default="RU",
        help_text=gettext_lazy("ISO 3166-1 alpha-2: валюта, государственная система учёта, формат идентификаторов."),
    )
    default_currency = models.CharField(gettext_lazy("Валюта"), max_length=3, default="RUB",
                                        help_text="ISO 4217 (RUB, KZT, BYN, UZS, KGS).")
    locale = models.CharField(gettext_lazy("Локаль интерфейса"), max_length=10, default="ru-RU",
                              help_text=gettext_lazy("BCP 47, например ru-RU, ru-KZ, kk-KZ, be-BY."))
    weight_unit = models.CharField(gettext_lazy("Единица массы"), max_length=10,
                                   choices=[("kg", gettext_lazy("Килограммы")), ("lb", gettext_lazy("Фунты"))], default="kg")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = gettext_lazy("Хозяйство")
        verbose_name_plural = gettext_lazy("Хозяйства")

    def __str__(self):
        return self.name


class User(AbstractBaseUser, PermissionsMixin):
    """Пользователь с UUID PK и 6 ролями."""

    class Role(models.TextChoices):
        ADMIN = "admin", gettext_lazy("Администратор")
        OWNER = "owner", gettext_lazy("Владелец")
        VET = "vet", gettext_lazy("Ветеринар")
        ZOOTECH = "zootech", gettext_lazy("Зоотехник")
        ACCOUNTANT = "accountant", gettext_lazy("Бухгалтер")
        VIEWER = "viewer", gettext_lazy("Наблюдатель")
        SUPPORT = "support", gettext_lazy("Поддержка")
        TEMP_ADMIN = "temp_admin", gettext_lazy("Временный администратор")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField("Email", unique=True)
    first_name = models.CharField(gettext_lazy("Имя"), max_length=150, blank=True)
    last_name = models.CharField(gettext_lazy("Фамилия"), max_length=150, blank=True)
    role = models.CharField(gettext_lazy("Роль"), max_length=20, choices=Role.choices, default=Role.VIEWER)
    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.PROTECT,
        related_name="users",
        verbose_name=gettext_lazy("Хозяйство"),
        null=True,
        blank=True,
    )
    is_active = models.BooleanField(gettext_lazy("Активен"), default=True)
    is_staff = models.BooleanField(gettext_lazy("Доступ к админке"), default=False)
    last_login = models.DateTimeField(gettext_lazy("Последний вход"), null=True, blank=True)
    date_joined = models.DateTimeField(gettext_lazy("Дата регистрации"), default=timezone.now)
    language = models.CharField(
        gettext_lazy("Язык интерфейса"), max_length=8, blank=True,
        choices=[("ru", "Русский"), ("en", "English")],
        help_text=gettext_lazy("Запоминается при переключении языка; на нём приходят письма."),
    )

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    class Meta:
        verbose_name = gettext_lazy("Пользователь")
        verbose_name_plural = gettext_lazy("Пользователи")
        ordering = ["email"]

    def __str__(self):
        return self.email

    @property
    def is_temporary_role(self):
        return self.role in (self.Role.SUPPORT, self.Role.TEMP_ADMIN)


class UserActionLog(models.Model):
    """Immutable аудит-лог всех значимых действий."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name="action_logs",
        verbose_name=gettext_lazy("Пользователь"),
    )
    action = models.CharField(gettext_lazy("Действие"), max_length=255)
    object_type = models.CharField(gettext_lazy("Тип объекта"), max_length=100, blank=True)
    object_id = models.UUIDField(gettext_lazy("ID объекта"), null=True, blank=True)
    ip_address = models.GenericIPAddressField(gettext_lazy("IP-адрес"), null=True, blank=True)
    user_agent = models.TextField("User-Agent", blank=True)
    is_support = models.BooleanField(gettext_lazy("Действие службы поддержки"), default=False)
    metadata = models.JSONField(gettext_lazy("Доп. данные"), default=dict, blank=True)
    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.PROTECT,
        related_name="action_logs",
        verbose_name=gettext_lazy("Хозяйство"),
        null=True,
        blank=True,
    )
    timestamp = models.DateTimeField(gettext_lazy("Время"), auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = gettext_lazy("Лог действий")
        verbose_name_plural = gettext_lazy("Логи действий")
        ordering = ["-timestamp"]
        # Immutable: no update/delete permissions by convention,
        # enforced at service layer

    def __str__(self):
        return f"{self.user} — {self.action} — {short_datetime(self.timestamp)}"

    def save(self, *args, **kwargs):
        if self.pk and UserActionLog.objects.filter(pk=self.pk).exists():
            raise ValueError("UserActionLog is immutable — updates are not allowed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("UserActionLog is immutable — deletion is not allowed.")
