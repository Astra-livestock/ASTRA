from django.apps import AppConfig
from django.utils.translation import gettext_lazy


class SpeciesCattleDairyConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.species_cattle_dairy"
    verbose_name = gettext_lazy("Молочный КРС")
