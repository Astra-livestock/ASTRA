from django.apps import AppConfig


class IntegrationConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.integration"
    verbose_name = "Интеграции"

    def ready(self):
        import apps.integration.checks  # noqa: F401
        import apps.integration.signals  # noqa: F401
