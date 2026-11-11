from django.apps import AppConfig


class CvConfig(AppConfig):
    """
    Компьютерное зрение: реестр ML-моделей, прогоны инференса,
    сессии подсчёта животных, оценка состояния здоровья (BCS 1-5).
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.cv"
    label = "cv"
    verbose_name = "Компьютерное зрение"
