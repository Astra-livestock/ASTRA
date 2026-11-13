from django.apps import AppConfig
from django.utils.translation import gettext_lazy


class MonitoringConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.monitoring"
    verbose_name = gettext_lazy("Мониторинг")

    def ready(self):
        from . import checks  # noqa: F401
