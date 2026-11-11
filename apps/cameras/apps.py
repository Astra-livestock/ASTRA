from django.apps import AppConfig


class CamerasConfig(AppConfig):
    """
    Учёт камер, сессий съёмки, RGB/depth-снимков и облаков точек.
    Адаптеры (ZED 2i / RealSense D435 / Mock) живут в apps.cameras.adapters
    и грузятся лениво — отсутствие SDK не должно ломать миграции.
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.cameras"
    label = "cameras"
    verbose_name = "Камеры и съёмка"
