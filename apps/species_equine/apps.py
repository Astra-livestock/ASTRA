from django.apps import AppConfig
from django.utils.translation import gettext_lazy


class SpeciesEquineConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.species_equine"
    verbose_name = gettext_lazy("Лошади")
