import os

# Override settings module BEFORE pytest-django loads Django
os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings.test"

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_cache():
    """
    Каждый тест начинается с пустого кэша (.full-review T-M7): ключи
    предыдущих тестов и прерванных прогонов (лимиты входа, статусы задач,
    vetis_mock:ltx:*) не влияют на результат. Кэш тестов — отдельная база
    Redis (TEST_REDIS_URL), брокер Celery — другая (TEST_BROKER_URL), поэтому
    очистка не трогает очередь задач.
    """
    from django.core.cache import cache

    cache.clear()
    yield


@pytest.fixture(autouse=True)
def _default_language():
    """
    Каждый тест начинается и заканчивается на языке по умолчанию (русском):
    запрос с английской cookie или Accept-Language активирует язык в потоке,
    и без сброса тексты ошибок в следующих тестах были бы английскими.
    """
    from django.conf import settings
    from django.utils import translation

    translation.activate(settings.LANGUAGE_CODE)
    yield
    translation.activate(settings.LANGUAGE_CODE)


# Общие фикстуры (.full-review T-L2) вместо setup_method в каждом классе
@pytest.fixture
def admin_user(db):
    from apps.accounts.tests.factories import UserFactory

    return UserFactory(role="admin")


@pytest.fixture
def api_client():
    from rest_framework.test import APIClient

    return APIClient()


@pytest.fixture
def admin_api(api_client, admin_user):
    """APIClient, авторизованный администратором своего хозяйства."""
    api_client.force_authenticate(admin_user)
    return api_client


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    """
    В CI процесс завершается сразу после отчётов pytest и coverage.

    OpenCV и ONNX Runtime держат собственные пулы потоков C++; при обычном
    завершении интерпретатора их статические деструкторы иногда вызывают
    std::terminate («terminate called without an active exception», код 134) —
    уже после того, как все тесты прошли и отчёт покрытия выведен. Результат
    прогона от этого не зависит, поэтому выходим с кодом pytest, минуя
    завершение нативных библиотек. Локально (без переменной CI) поведение
    обычное.
    """
    if os.environ.get("CI", "").lower() not in ("1", "true"):
        return
    import sys

    session = getattr(config, "_astra_session", None)
    status = getattr(session, "exitstatus", None)
    if status is None:
        return
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(int(status))


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session):
    session.config._astra_session = session
