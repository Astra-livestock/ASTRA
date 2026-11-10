from django.apps import AppConfig


class VeterinaryConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.veterinary"
    verbose_name = "Ветеринария"

    def ready(self):
        from . import signals  # noqa: F401
