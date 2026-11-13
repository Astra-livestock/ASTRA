from django.apps import AppConfig
from django.utils.translation import gettext_lazy


class FinanceConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.finance"
    label = "finance"
    verbose_name = gettext_lazy("Финансы и себестоимость")

    def ready(self):
        # Импорт сигналов при старте приложения.
        from apps.finance import signals  # noqa: F401
