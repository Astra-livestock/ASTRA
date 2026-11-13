from django.apps import AppConfig
from django.utils.translation import gettext_lazy


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.core"
    verbose_name = gettext_lazy("Ядро учёта")

    def ready(self):
        from . import signals  # noqa: F401
        from .i18n import connect_celery_signals

        connect_celery_signals()
