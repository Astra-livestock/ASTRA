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
