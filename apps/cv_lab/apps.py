from django.apps import AppConfig
from django.utils.translation import gettext_lazy


class CvLabConfig(AppConfig):
    """Лаборатория CV: оценка качества моделей, дообучение, live-телеметрия."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.cv_lab"
    label = "cv_lab"
    verbose_name = gettext_lazy("Лаборатория CV")
