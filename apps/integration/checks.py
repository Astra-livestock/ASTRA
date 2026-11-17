"""
Системные проверки Django для интеграции ВетИС (manage.py check, старт web).
"""
from django.conf import settings
from django.core.checks import Warning, register
from django.utils.translation import gettext


@register(deploy=True)
def vetis_mock_in_production(app_configs, **kwargs):
    if getattr(settings, "DEBUG", False):
        return []
    if getattr(settings, "VETIS_ENV", "mock") == "mock" and getattr(settings, "HERRIOT_ENABLED", False):
        return [Warning(
            gettext("VETIS_ENV=mock при HERRIOT_ENABLED=True: события учёта отправляются во "
                    "встроенный СИМУЛЯТОР ВетИС, а не в государственную систему."),
            hint=gettext("Для работы с ВетИС задайте VETIS_ENV=t2|prod и реквизиты VETIS_*; "
                         "для демонстрации без ВетИС это предупреждение можно игнорировать."),
            id="integration.W001",
        )]
    return []


@register(deploy=True)
def vetis_url_matches_env(app_configs, **kwargs):
    """VETIS_BASE_URL не выводится из VETIS_ENV: prod с адресом тестового контура
    молча отправлял бы данные в T2."""
    env = (getattr(settings, "VETIS_ENV", "mock") or "mock").lower()
    url = getattr(settings, "VETIS_BASE_URL", "") or ""
    if env == "prod" and "api2.vetrf.ru" in url:
        return [Warning(
            gettext("VETIS_ENV=prod, но VETIS_BASE_URL={url} — это тестовый контур ВетИС (T2).").format(url=url),
            hint=gettext("Рабочий адрес: https://api.vetrf.ru (уточните в документации Россельхознадзора)."),
            id="integration.W002",
        )]
    if env == "t2" and url and "api2.vetrf.ru" not in url:
        return [Warning(
            gettext("VETIS_ENV=t2, но VETIS_BASE_URL={url} не похож на тестовый контур (api2.vetrf.ru).").format(url=url),
            hint=gettext("Проверьте, что тестовые данные не уходят в рабочую систему."),
            id="integration.W003",
        )]
    return []
