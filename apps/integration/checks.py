"""
Системные проверки Django для интеграции ВетИС (manage.py check, старт web).
"""
from django.conf import settings
from django.core.checks import Warning, register


@register(deploy=True)
def vetis_mock_in_production(app_configs, **kwargs):
    if getattr(settings, "DEBUG", False):
        return []
    if getattr(settings, "VETIS_ENV", "mock") == "mock" and getattr(settings, "HERRIOT_ENABLED", False):
        return [Warning(
            "VETIS_ENV=mock при HERRIOT_ENABLED=True: события учёта отправляются во "
            "встроенный СИМУЛЯТОР ВетИС, а не в государственную систему.",
            hint="Для работы с ВетИС задайте VETIS_ENV=t2|prod и реквизиты VETIS_*; "
                 "для демонстрации без ВетИС это предупреждение можно игнорировать.",
            id="integration.W001",
        )]
    return []
