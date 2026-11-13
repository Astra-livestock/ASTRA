from django.apps import AppConfig
from django.utils.translation import gettext_lazy


class SpeciesMrsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.species_mrs"
    verbose_name = gettext_lazy("МРС (овцы, козы)")
