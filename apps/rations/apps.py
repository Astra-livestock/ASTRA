from django.apps import AppConfig
from django.utils.translation import gettext_lazy


class RationsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.rations"
    label = "rations"
    verbose_name = gettext_lazy("Рационы")
