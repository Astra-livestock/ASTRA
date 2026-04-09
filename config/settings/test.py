"""
Тестовые настройки.
CI: PostgreSQL + Redis (как в production).
Локально без Docker: SQLite + locmem (fallback).
Управление: TEST_USE_SQLITE=1 для локального прогона без PostgreSQL.
"""
import os

from .base import *  # noqa: F401,F403

DEBUG = False

_use_sqlite = os.environ.get("TEST_USE_SQLITE", "0") == "1"

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
if _use_sqlite:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": ":memory:",
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("TEST_DB_NAME", "test_farmdb"),
            "HOST": os.environ.get("TEST_DB_HOST", "localhost"),
            "PORT": os.environ.get("TEST_DB_PORT", "5432"),
            "USER": os.environ.get("TEST_DB_USER", "postgres"),
            "PASSWORD": os.environ.get("TEST_DB_PASSWORD", "postgres"),
        }
    }

# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------
if _use_sqlite:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/2"),
        }
    }

# ---------------------------------------------------------------------------
# Celery — eager для скорости тестов, но transport реальный
# ---------------------------------------------------------------------------
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_BROKER_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/3")

# Быстрый хешер для тестов
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.MD5PasswordHasher",
]

# Throttling выключен в тестах
REST_FRAMEWORK["DEFAULT_THROTTLE_CLASSES"] = ()  # noqa: F405

# Email — in-memory
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
