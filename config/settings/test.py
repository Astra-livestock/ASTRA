"""
Тестовые настройки.

Обязательно PostgreSQL + Redis — как в production.
SQLite-fallback удалён: расхождения (JSONB, GIN-индексы, SELECT FOR UPDATE SKIP LOCKED,
bytea, транзакционная семантика) приводят к ложно-зелёным тестам.

Локально: docker compose -f docker-compose.dev.yml up -d, затем pytest.

Celery: по умолчанию EAGER для скорости юнит-тестов.
Для интеграционных тестов задать CELERY_EAGER=0 — тогда используется реальный broker.
"""
import os
import tempfile
from pathlib import Path

from .base import *  # noqa: F401,F403

DEBUG = False

# ---------------------------------------------------------------------------
# Database — PostgreSQL only
# ---------------------------------------------------------------------------
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("TEST_DB_NAME", "test_farmdb"),
        "HOST": os.environ.get("TEST_DB_HOST", "localhost"),
        "PORT": os.environ.get("TEST_DB_PORT", "5432"),
        # По умолчанию — те же учётные данные, что у docker-compose.dev.yml (.env)
        "USER": os.environ.get("TEST_DB_USER", os.environ.get("DB_USER", "farmuser")),
        "PASSWORD": os.environ.get("TEST_DB_PASSWORD", os.environ.get("DB_PASSWORD", "astra_db_password")),
        "ATOMIC_REQUESTS": True,
    }
}

if not SECRET_KEY:  # noqa: F405
    SECRET_KEY = "test-secret-key-not-for-production"

# ---------------------------------------------------------------------------
# Cache — Redis only
# ---------------------------------------------------------------------------
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/2"),
    }
}

# ---------------------------------------------------------------------------
# Celery
# ---------------------------------------------------------------------------
# EAGER=1 (дефолт) — задачи выполняются синхронно in-process, не трогая broker.
# EAGER=0 — используется реальный Redis-broker; обязательно для integration-тестов
# Outbox pattern'а (select_for_update skip_locked, celery-beat rotation).
_celery_eager = os.environ.get("CELERY_EAGER", "1") == "1"
CELERY_TASK_ALWAYS_EAGER = _celery_eager
# Фоновый поток владельца записи в тестах не запускается: шаг владельца
# вызывается явно (process_owner_commands)
RECORDING_OWNER_WATCHER = False
RECORDING_STOP_WAIT_SEC = 0
CELERY_TASK_EAGER_PROPAGATES = True
# Отдельная база Redis: cache.clear() в тестах (FLUSHDB) не должен стирать очередь
CELERY_BROKER_URL = os.environ.get("TEST_BROKER_URL", "redis://localhost:6379/3")

# Быстрый хешер для тестов
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.MD5PasswordHasher",
]

# Throttling выключен в тестах
REST_FRAMEWORK["DEFAULT_THROTTLE_CLASSES"] = ()  # noqa: F405

# Email — in-memory
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"

# Файлы тестов — во временный каталог, а не в media/ проекта
MEDIA_ROOT = Path(tempfile.gettempdir()) / "astra-test-media"
MEDIA_ACCEL_REDIRECT = False

# Служебные токены поддержки в тестах (apps/accounts/tests/tokens.py)
SUPPORT_JWT_SIGNING_KEY = "test-support-signing-key-0123456789abcdef"

# Плашка демо-режима не зависит от локального .env разработчика
DEMO_MODE = False
