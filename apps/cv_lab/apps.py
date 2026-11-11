from django.apps import AppConfig


class CvLabConfig(AppConfig):
    """Лаборатория CV: оценка качества моделей, дообучение, live-телеметрия."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.cv_lab"
    label = "cv_lab"
    verbose_name = "Лаборатория CV"
