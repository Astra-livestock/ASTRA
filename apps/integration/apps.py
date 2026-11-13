from django.apps import AppConfig
from django.utils.translation import gettext_lazy


class IntegrationConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.integration"
    verbose_name = gettext_lazy("Интеграции")

    def ready(self):
        import apps.integration.checks  # noqa: F401
        import apps.integration.signals  # noqa: F401
