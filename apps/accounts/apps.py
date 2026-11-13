from django.apps import AppConfig
from django.utils.translation import gettext_lazy


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.accounts"
    verbose_name = gettext_lazy("Учётные записи")

    def ready(self):
        from . import (
            login_guard,  # noqa: F401  (сигналы неудачного/успешного входа)
            schema,  # noqa: F401  (JWT в OpenAPI-схеме)
        )
