"""
Проверки небезопасных значений по умолчанию на рабочем сервере
(.full-review S-H3, L-7): manage.py check --deploy и мониторинг.
"""
from django.conf import settings
from django.core.checks import Warning, register

DEFAULT_SECRETS = {"astra_db_password", "astra_redis_password", "change-me-strong-password"}
DEMO_EMAILS = ("admin@astra.local", "vet@astra.local", "zootech@astra.local",
               "viewer@astra.local", "support@astra.local")


def insecure_defaults() -> list[str]:
    problems = []
    db_password = settings.DATABASES["default"].get("PASSWORD", "")
    if db_password in DEFAULT_SECRETS:
        problems.append("Пароль PostgreSQL по умолчанию (DB_PASSWORD) — задайте свой в .env.")
    broker = getattr(settings, "CELERY_BROKER_URL", "")
    if any(f":{p}@" in broker for p in DEFAULT_SECRETS):
        problems.append("Пароль Redis по умолчанию (REDIS_PASSWORD) — задайте свой в .env.")
    try:
        from apps.accounts.models import User

        for user in User.objects.filter(email__in=DEMO_EMAILS, is_active=True):
            if user.check_password("testpass123"):
                problems.append(
                    "Активны демо-учётки с паролем testpass123 (admin@astra.local и др.) — "
                    "отключите их или смените пароли.",
                )
                break
    except Exception:  # БД ещё не мигрирована (первый check при сборке)
        pass
    return problems


@register(deploy=True)
def insecure_defaults_check(app_configs, **kwargs):
    if getattr(settings, "DEBUG", False):
        return []
    return [
        Warning(text, id=f"monitoring.W00{i}", hint="Документация: README → «Развёртывание для реального хозяйства».")
        for i, text in enumerate(insecure_defaults(), start=1)
    ]
