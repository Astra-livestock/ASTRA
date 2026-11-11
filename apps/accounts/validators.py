"""Валидаторы паролей проекта."""
from django.core.exceptions import ValidationError

# Пароли, которые встречаются в коде, документации и шаблонах проекта
KNOWN_DEFAULT_PASSWORDS = frozenset({
    "testpass123", "changeme1234", "astra_db_password", "astra_redis_password", "astra_mqtt_password",
    "change-me-strong-password",
})


class KnownDefaultPasswordValidator:
    """Запрещает пароли, опубликованные в репозитории (.full-review S-H3)."""

    def validate(self, password, user=None):
        if password.strip().lower() in KNOWN_DEFAULT_PASSWORDS:
            raise ValidationError(
                "Этот пароль опубликован в документации проекта и известен всем.",
                code="password_known_default",
            )

    def get_help_text(self):
        return "Пароль не должен совпадать с примерами из документации проекта."
