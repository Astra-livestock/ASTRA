from django.apps import AppConfig
from django.utils.translation import gettext_lazy


class FeedConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.feed"
    label = "feed"
    verbose_name = gettext_lazy("Кормовой склад")
