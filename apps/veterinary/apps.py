from django.apps import AppConfig
from django.utils.translation import gettext_lazy


class VeterinaryConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.veterinary"
    verbose_name = gettext_lazy("Ветеринария")

    def ready(self):
        from . import signals  # noqa: F401
