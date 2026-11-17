"""
Проверки небезопасных значений по умолчанию на рабочем сервере
: manage.py check --deploy и мониторинг.
"""
from django.conf import settings
from django.core.checks import Warning, register
from django.db import DatabaseError
from django.utils.translation import gettext

DEFAULT_SECRETS = {"astra_db_password", "astra_redis_password", "astra_mqtt_password", "change-me-strong-password"}
DEMO_EMAILS = ("admin@astra.local", "vet@astra.local", "zootech@astra.local", "owner@astra.local",
               "accountant@astra.local", "viewer@astra.local", "support@astra.local")


def insecure_defaults() -> list[str]:
    problems = []
    db_password = settings.DATABASES["default"].get("PASSWORD", "")
    if db_password in DEFAULT_SECRETS:
        problems.append(gettext("Пароль PostgreSQL по умолчанию (DB_PASSWORD) — задайте свой в .env."))
    broker = getattr(settings, "CELERY_BROKER_URL", "")
    if any(f":{p}@" in broker for p in DEFAULT_SECRETS):
        problems.append(gettext("Пароль Redis по умолчанию (REDIS_PASSWORD) — задайте свой в .env."))
    if getattr(settings, "MQTT_ENABLED", False) and getattr(settings, "MQTT_PASSWORD", "") in DEFAULT_SECRETS:
        problems.append(gettext("Пароль брокера MQTT по умолчанию (MQTT_PASSWORD) — задайте свой в .env."))
    try:
        from apps.accounts.models import User

        for user in User.objects.filter(email__in=DEMO_EMAILS, is_active=True):
            if user.check_password("testpass123"):
                problems.append(gettext(
                    "Активны демо-учётные записи с паролем testpass123 (admin@astra.local и другие) — "
                    "отключите их или смените пароли.",
                ))
                break
    except DatabaseError:  # БД ещё не мигрирована (первый check при сборке)
        pass  # noqa: S110 — отсутствие таблиц здесь ожидаемо
    return problems


@register(deploy=True)
def insecure_defaults_check(app_configs, **kwargs):
    if getattr(settings, "DEBUG", False):
        return []
    return [
        Warning(text, id=f"monitoring.W00{i}", hint=gettext("Документация: docs/DEPLOYMENT.md → «Развёртывание для реального хозяйства»."))
        for i, text in enumerate(insecure_defaults(), start=1)
    ]


def dev_settings_in_prod() -> list[str]:
    """
    Значения из dev-файла .env, попавшие на рабочий сервер.
    Не блокируют запуск (демо-стенд — законный сценарий), но видны в
    `manage.py check --deploy` при каждом старте web.
    """
    import os

    problems = []
    if os.environ.get("DEBUG", "").lower() in {"1", "true", "yes", "on"}:
        problems.append(gettext("DEBUG=True в окружении: в prod он игнорируется, но .env похож на файл разработки."))
    if getattr(settings, "EMAIL_BACKEND", "").endswith("console.EmailBackend"):
        problems.append(gettext("EMAIL_BACKEND=console: письма (сброс пароля, уведомления) никуда не отправляются."))
    if os.environ.get("DEMO_DATA", "").lower() in {"1", "true", "yes"}:
        problems.append(gettext("DEMO_DATA=true: в пустую базу будут загружены демо-учётные записи с известным паролем."))
    return problems


@register(deploy=True)
def dev_settings_check(app_configs, **kwargs):
    if getattr(settings, "DEBUG", False):
        return []
    return [
        Warning(text, id=f"monitoring.W1{i:02d}", hint=gettext("Для сервера используйте значения из .env.example."))
        for i, text in enumerate(dev_settings_in_prod(), start=1)
    ]
