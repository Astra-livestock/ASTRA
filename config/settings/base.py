"""
Общие настройки для всех окружений (base).
"""
from datetime import timedelta
from pathlib import Path

import environ
import structlog

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env(
    DEBUG=(bool, False),
    # Безопасное умолчание — пусто; dev.py разрешает localhost
    ALLOWED_HOSTS=(list, []),
    MINIO_ENABLED=(bool, False),
    MQTT_ENABLED=(bool, False),
)

env_file = BASE_DIR / ".env"
if env_file.exists():
    environ.Env.read_env(str(env_file))


def env_secret(name: str, default: str = "") -> str:
    """
    Секрет из переменной NAME или из файла NAME_FILE (Docker secrets):
    значения в файлах не видны в `docker inspect`
    и /proc/*/environ. Переменная окружения имеет приоритет.
    """
    value = env(name, default="")
    path = env(f"{name}_FILE", default="")
    if not value and path and Path(path).is_file():
        value = Path(path).read_text(encoding="utf-8").strip()
    return value or default


def with_redis_password(url: str) -> str:
    """Подставить пароль из REDIS_PASSWORD_FILE в URL Redis (если файл задан)."""
    if not env("REDIS_PASSWORD_FILE", default=""):
        return url
    from urllib.parse import quote, urlsplit, urlunsplit

    password = env_secret("REDIS_PASSWORD")
    parts = urlsplit(url)
    host = (parts.hostname or "") + (f":{parts.port}" if parts.port else "")
    return urlunsplit(parts._replace(netloc=f":{quote(password, safe='')}@{host}"))


# SECRET_KEY: из окружения/.env; иначе — из файла, который в Docker создаёт
# scripts/entrypoint.sh (том app_secrets). Файл читается здесь, а не только в
# entrypoint, чтобы работали и `docker compose exec web python manage.py ...`.
# Пустой ключ допустим только в dev/test; prod.py проверяет его наличие.
SECRET_KEY = env("SECRET_KEY", default="")
_secret_key_file = Path(env("SECRET_KEY_FILE", default="/var/lib/astra/secret_key"))
if (not SECRET_KEY or SECRET_KEY.startswith("change-me")) and _secret_key_file.is_file():
    SECRET_KEY = _secret_key_file.read_text(encoding="utf-8").strip()
DEBUG = env("DEBUG")
ALLOWED_HOSTS = env("ALLOWED_HOSTS")

# ---------------------------------------------------------------------------
# Apps — статический список, feature-gating через License + Tenant
# ---------------------------------------------------------------------------
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",  # pg_trgm-индексы поиска
    # Third-party
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "django_celery_beat",
    "simple_history",
    "django_structlog",
    "drf_spectacular",
    "drf_spectacular_sidecar",  # статика Swagger UI локально (CSP без внешних CDN)
    # Local — core
    "apps.accounts",
    "apps.licensing",
    "apps.monitoring",
    # Local — ядро
    "apps.core",
    "apps.events",
    "apps.species_mrs",
    "apps.species_cattle_dairy",
    "apps.species_cattle_beef",
    "apps.species_equine",
    # Local — модули
    "apps.veterinary",
    "apps.integration",
    # Камеры и компьютерное зрение: подсчёт, оценка состояния, лаборатория CV
    "apps.cameras",
    "apps.cv",
    "apps.cv_lab",
    "apps.iot",
    # Хозяйственные модули: корма, рационы, финансы, гос-системы СНГ
    "apps.feed",
    "apps.rations",
    "apps.finance",
    "apps.cis",
    "apps.notifications",
    "apps.analytics",
]

# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "apps.core.i18n.LanguageMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.core.i18n.UserLanguageMiddleware",
    "apps.accounts.middleware.TenantMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "apps.core.security.SecurityHeadersMiddleware",
    "simple_history.middleware.HistoryRequestMiddleware",
    "django_structlog.middlewares.RequestMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.template.context_processors.i18n",
                "django.template.context_processors.media",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.accounts.context_processors.rbac",
                "apps.core.context_processors.demo_mode",
                "apps.core.context_processors.csp_nonce",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# ---------------------------------------------------------------------------
# Database — PostgreSQL 17
# ---------------------------------------------------------------------------
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("DB_NAME", default="farmdb"),
        "USER": env("DB_USER", default="farmuser"),
        "PASSWORD": env_secret("DB_PASSWORD"),
        "HOST": env("DB_HOST", default="db"),
        "PORT": env("DB_PORT", default="5432"),
        # Каждый HTTP-запрос — одна транзакция: событие учёта, outbox-запись
        # и аудит сохраняются вместе или не сохраняются вовсе.
        "ATOMIC_REQUESTS": True,
        # Переиспользование соединений между запросами (без пула каждое
        # обращение открывало новое соединение); health-check соединения.
        "CONN_MAX_AGE": env.int("DB_CONN_MAX_AGE", default=60),
        "CONN_HEALTH_CHECKS": True,
    }
}

# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
AUTH_USER_MODEL = "accounts.User"
# Дополнительные origin'ы (через запятую), например https://farm.example.ru.
# Запросы через nginx проходят проверку и без этого: nginx передаёт Host с портом.
CSRF_TRUSTED_ORIGINS = [
    "https://localhost",
    "https://127.0.0.1",
    "http://localhost",
    "http://127.0.0.1",
    *env.list("CSRF_TRUSTED_ORIGINS", default=[]),
]

LOGIN_URL = "/accounts/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/accounts/login/"

# Защита входа от подбора паролей: apps/accounts/login_guard.py
AUTHENTICATION_BACKENDS = ["apps.accounts.login_guard.RateLimitedModelBackend"]
LOGIN_MAX_FAILURES = env.int("LOGIN_MAX_FAILURES", default=10)          # на пару IP + email
LOGIN_MAX_FAILURES_PER_IP = env.int("LOGIN_MAX_FAILURES_PER_IP", default=50)
LOGIN_LOCKOUT_SECONDS = env.int("LOGIN_LOCKOUT_SECONDS", default=900)   # 15 минут

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
    {"NAME": "apps.accounts.validators.KnownDefaultPasswordValidator"},
]

# ---------------------------------------------------------------------------
# i18n / tz
# ---------------------------------------------------------------------------
# Демо-стенд (DEMO_DATA=true): на каждой странице плашка о том, что пароли
# демо-аккаунтов известны всем (apps.core.context_processors.demo_mode)
DEMO_MODE = env.bool("DEMO_DATA", default=False)

LANGUAGE_CODE = "ru"
# Интерфейс: русский по умолчанию, английский — переключателем (apps.core.i18n).
LANGUAGES = [("ru", "Русский"), ("en", "English")]
LOCALE_PATHS = [BASE_DIR / "locale"]
# Форматы дат по языку интерфейса: «17.11.2026» и «17 Nov 2026»
FORMAT_MODULE_PATH = ["config.formats"]
LANGUAGE_COOKIE_AGE = 365 * 24 * 3600
LANGUAGE_COOKIE_SECURE = not DEBUG
LANGUAGE_COOKIE_SAMESITE = "Lax"
TIME_ZONE = "Asia/Yekaterinburg"
USE_I18N = True
USE_TZ = True

# ---------------------------------------------------------------------------
# Static / Media
# ---------------------------------------------------------------------------
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
MEDIA_URL = "/media/"
# True — файлы отдаёт nginx по X-Accel-Redirect после проверки прав в Django
# (prod за nginx); False — отдаёт сам Django (runserver, тесты).
MEDIA_ACCEL_REDIRECT = env.bool("MEDIA_ACCEL_REDIRECT", default=False)
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------------------
# DRF
# ---------------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        # JWT первым: анонимный запрос получает 401 с WWW-Authenticate: Bearer.
        # Сессия — для fetch() со страниц сайта; CSRF при этом проверяет DRF.
        "apps.accounts.authentication.BlacklistAwareJWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticated",
        "apps.accounts.permissions.TenantPermission",
    ),
    "EXCEPTION_HANDLER": "apps.core.exceptions.api_exception_handler",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 50,
    "DEFAULT_THROTTLE_CLASSES": (
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ),
    # За nginx ровно один прокси: клиентский IP — последний в X-Forwarded-For.
    # Без этого лимит API обходился подменой заголовка.
    "NUM_PROXIES": 1,
    "DEFAULT_THROTTLE_RATES": {
        "anon": "30/minute",
        "user": "300/minute",
    },
}

# ---------------------------------------------------------------------------
# SimpleJWT
# ---------------------------------------------------------------------------
SIMPLE_JWT = {
    # Короткий access: после выхода/кражи токен живёт не дольше 15 минут;
    # клиент обновляет его через refresh
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=env.int("JWT_ACCESS_MINUTES", default=15)),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "user_id",
}

# OpenAPI: /api/schema/ и /api/docs/ — только после входа
SPECTACULAR_SETTINGS = {
    "TITLE": "АСТРА API",
    "DESCRIPTION": (
        "REST API учёта животных. Аутентификация: JWT (POST /api/auth/login/ → "
        "Authorization: Bearer <access>). Ошибки: {\"detail\": \"...\"} или "
        "{\"поле\": [\"...\"]}; коды 400, 401, 403, 404, 405, 409, 429, 503 "
        "(режим обслуживания хозяйства). Подробно: docs/API.md."
    ),
    "VERSION": "2.2.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "SERVE_PERMISSIONS": ["rest_framework.permissions.IsAuthenticated"],
    "SERVE_AUTHENTICATION": [
        "rest_framework.authentication.SessionAuthentication",
        "apps.accounts.authentication.BlacklistAwareJWTAuthentication",
    ],
    "SWAGGER_UI_DIST": "SIDECAR",
    "SWAGGER_UI_FAVICON_HREF": "SIDECAR",
    "REDOC_DIST": "SIDECAR",
    "COMPONENT_SPLIT_REQUEST": True,
    # Несколько моделей с полем status — понятные имена перечислений в схеме
    "ENUM_NAME_OVERRIDES": {
        "AnimalStatusEnum": "apps.core.models.Animal.Status",
        "VetScheduleStatusEnum": "apps.veterinary.models.VetSchedule.Status",
        "OutboxStatusEnum": "apps.integration.models.OutboxEvent.EventStatus",
        "ReconciliationStatusEnum": "apps.integration.models.ReconciliationConflict.Status",
        "CountingDirectionEnum": "apps.cv.models.CountingSession.Direction",
        "CountingEventDirectionEnum": "apps.cv.models.CountingEvent.Direction",
        "SyncDirectionEnum": "apps.integration.models.SyncLog.Direction",
    },
}

# ---------------------------------------------------------------------------
# Celery
# ---------------------------------------------------------------------------
CELERY_BROKER_URL = with_redis_password(env("CELERY_BROKER_URL", default="redis://redis:6379/0"))
CELERY_RESULT_BACKEND = with_redis_password(env("CELERY_RESULT_BACKEND", default="redis://redis:6379/0"))
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE
# Worker в docker-compose запускается с `-Q default`. Без явной default-очереди
# Celery кладёт задачи (.delay() и celery-beat) в очередь "celery", которую
# никто не слушает → PDF, импорт, письма, бэкапы и outbox ВетИС не выполняются.
CELERY_TASK_DEFAULT_QUEUE = "default"
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
# Надёжная доставка: задача подтверждается после
# выполнения, а не при получении — при перезапуске/падении воркера она
# вернётся в очередь; по одной задаче на процесс (длинные PDF не блокируют
# очередь ВетИС); результаты не храним — статусы задач идут через кэш.
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_SOFT_TIME_LIMIT = 1500
CELERY_TASK_TIME_LIMIT = 1800
CELERY_BROKER_TRANSPORT_OPTIONS = {"visibility_timeout": 3600}
# Очереди: default — всё прикладное; cv — камеры и инференс (OpenCV, ONNX
# Runtime); cv_lab — лаборатория CV (метрики, отчёты, разметка); обучение и
# дообучение моделей — cv_lab_training, её слушает только отдельный воркер
# celery-trainer (образ с PyTorch/Ultralytics, профиль training в compose).
CELERY_TASK_ROUTES = {
    "apps.cv_lab.tasks.train_lab_model_task": {"queue": "cv_lab_training"},
    "apps.cameras.tasks.*": {"queue": "cv"},
    "apps.cv.tasks.*": {"queue": "cv"},
    "apps.cv_lab.tasks.*": {"queue": "cv_lab"},
}
# Логи воркера и beat — через LOGGING Django (JSON в prod, время в UTC), а не
# собственным форматтером Celery с местным временем
CELERY_WORKER_HIJACK_ROOT_LOGGER = False

from celery.schedules import crontab  # noqa: E402

CELERY_BEAT_SCHEDULE = {
    "daily-backup": {
        "task": "apps.monitoring.tasks.daily_backup",
        "schedule": crontab(hour=2, minute=0),
    },
    "outbox-retry": {
        # раз в минуту (с бюджетом 120 с на запуск): до ~3000 событий в час
        # вместо 600 при запуске раз в 5 минут
        "task": "apps.integration.tasks.outbox_retry",
        "schedule": crontab(minute="*"),
    },
    "outbox-poll-results": {
        "task": "apps.integration.tasks.outbox_poll_results",
        "schedule": crontab(minute="*"),  # каждая минута; per-event backoff внутри
    },
    "dead-letter-notify": {
        "task": "apps.integration.tasks.dead_letter_notify",
        "schedule": crontab(minute=0),
    },
    "refresh-vetis-dictionaries": {
        "task": "apps.integration.tasks.refresh_vetis_dictionaries",
        "schedule": crontab(hour=3, minute=15),  # раз в сутки ночью
    },
    "reconcile-vetis-changes": {
        "task": "apps.integration.tasks.reconcile_vetis_changes",
        "schedule": crontab(minute=20),  # ежечасно в .20
    },
    "overdue-vet-reminders": {
        "task": "apps.notifications.tasks.send_overdue_vet_reminders",
        "schedule": crontab(hour=7, minute=0),
    },
    "cleanup-temporary-media": {
        "task": "apps.core.tasks.cleanup_temporary_media",
        "schedule": crontab(hour=4, minute=0),
    },
    # Мониторинг: heartbeat подтверждает работу beat+worker, проверка здоровья
    # уведомляет администраторов о проблемах (диск, бэкап, WAL, Celery, ВетИС, TLS)
    "heartbeat": {
        "task": "apps.monitoring.tasks.heartbeat",
        "schedule": crontab(minute="*"),
    },
    "weekly-base-backup": {
        # базовая копия для восстановления на момент времени (PITR) — вс 03:00
        "task": "apps.monitoring.tasks.weekly_base_backup",
        "schedule": crontab(hour=3, minute=0, day_of_week=0),
    },
    "cleanup-old-records": {
        "task": "apps.monitoring.tasks.cleanup_old_records",
        "schedule": crontab(hour=4, minute=30),
    },
    "system-health-check": {
        "task": "apps.monitoring.tasks.system_health_check",
        "schedule": crontab(minute="*/15"),
    },
    # Записи камер, чей процесс-владелец остановлен (перезапуск), получают итог
    "reconcile-recordings": {
        "task": "apps.cameras.tasks.reconcile_recordings",
        "schedule": crontab(minute="*/5"),
    },
}

# Хост nginx для проверки срока TLS-сертификата (в Docker — сервис nginx)
TLS_CHECK_HOST = env("TLS_CHECK_HOST", default="")

# ---------------------------------------------------------------------------
# ВетИС.API integration (Цербер / Хорриот / Меркурий)
# ---------------------------------------------------------------------------
# VETIS_ENV переключает реализацию транспорта:
#   mock — in-process симулятор T2 (dev/test/demo, не требует кредов)
#   t2   — реальный тестовый контур api2.vetrf.ru:8002
#   prod — продакшн api.vetrf.ru
VETIS_ENV = env("VETIS_ENV", default="mock")
VETIS_BASE_URL = env("VETIS_BASE_URL", default="")
VETIS_USERNAME = env("VETIS_USERNAME", default="")
VETIS_PASSWORD = env("VETIS_PASSWORD", default="")
VETIS_API_KEY = env("VETIS_API_KEY", default="")
VETIS_ISSUER_ID = env("VETIS_ISSUER_ID", default="")
VETIS_TIMEOUT = env.int("VETIS_TIMEOUT", default=30)
VETIS_MOCK_SCENARIO = env("VETIS_MOCK_SCENARIO", default="happy")

# Legacy HERRIOT_* (обратная совместимость со старыми .env)
HERRIOT_API_URL = env("HERRIOT_API_URL", default="")
HERRIOT_BASE_URL = env("HERRIOT_BASE_URL", default="")
HERRIOT_API_KEY = env("HERRIOT_API_KEY", default="")
HERRIOT_API_LOGIN = env("HERRIOT_API_LOGIN", default="")
HERRIOT_ISSUER_ID = env("HERRIOT_ISSUER_ID", default="")
HERRIOT_TIMEOUT = env.int("HERRIOT_TIMEOUT", default=30)
HERRIOT_ENABLED = env.bool("HERRIOT_ENABLED", default=False)

# ---------------------------------------------------------------------------
# Cache — Redis
# ---------------------------------------------------------------------------
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": with_redis_password(env("REDIS_URL", default="redis://redis:6379/1")),
    }
}

# ---------------------------------------------------------------------------
# Logging — structlog
# ---------------------------------------------------------------------------
def build_log_formatter(json: bool) -> dict:
    """
    Формат логов: JSON в production (сбор и поиск), читаемый — в разработке.
    format_exc_info/dict_tracebacks: исключения попадают в лог целиком
    (раньше JSONRenderer терял traceback).
    """
    renderer = structlog.processors.JSONRenderer(ensure_ascii=False) if json else structlog.dev.ConsoleRenderer()
    exc = structlog.processors.dict_tracebacks if json else structlog.processors.format_exc_info
    return {
        "()": structlog.stdlib.ProcessorFormatter,
        "foreign_pre_chain": [
            structlog.stdlib.add_logger_name,
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
        ],
        "processors": [
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            exc,
            renderer,
        ],
    }


LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "json": build_log_formatter(json=not DEBUG),
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "json",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
    "loggers": {
        "django": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "celery": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}

structlog.configure(
    processors=[
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.filter_by_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.UnicodeDecoder(),
        structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
    ],
    logger_factory=structlog.stdlib.LoggerFactory(),
    wrapper_class=structlog.stdlib.BoundLogger,
    cache_logger_on_first_use=True,
)

# ---------------------------------------------------------------------------
# S3-хранилище (SeaweedFS, профиль compose `storage`); имя флага историческое
# ---------------------------------------------------------------------------
MINIO_ENABLED = env("MINIO_ENABLED")

# ---------------------------------------------------------------------------
# IoT: брокер MQTT (Mosquitto, профиль compose `iot`) и приём телеметрии
# ---------------------------------------------------------------------------
# MQTT_ENABLED — брокер включён: /api/health/ проверяет его доступность.
MQTT_ENABLED = env("MQTT_ENABLED")
MQTT_BROKER_HOST = env.str("MQTT_BROKER_HOST", default="mosquitto")
MQTT_BROKER_PORT = env.int("MQTT_BROKER_PORT", default=1883)
MQTT_USERNAME = env.str("MQTT_USERNAME", default="farm-app")
MQTT_PASSWORD = env_secret("MQTT_PASSWORD")
MQTT_USE_TLS = env.bool("MQTT_USE_TLS", default=False)
MQTT_CA_PATH = env.str("MQTT_CA_PATH", default="")
# Файлы паролей и ACL брокера (общий том mqtt_auth); пишет mosquitto_provision
MQTT_AUTH_DIR = Path(env.str("MQTT_AUTH_DIR", default=str(BASE_DIR / "mqtt_auth")))

# ---------------------------------------------------------------------------
# Support JWT signing key (separate from SECRET_KEY)
# ---------------------------------------------------------------------------
SUPPORT_JWT_SIGNING_KEY = env("SUPPORT_JWT_SIGNING_KEY", default="")
_support_key_file = Path(env("SUPPORT_JWT_SIGNING_KEY_FILE", default="/var/lib/astra/support_jwt_key"))
if not SUPPORT_JWT_SIGNING_KEY and _support_key_file.is_file():
    SUPPORT_JWT_SIGNING_KEY = _support_key_file.read_text(encoding="utf-8").strip()

# ---------------------------------------------------------------------------
# Камеры и компьютерное зрение (apps.cameras, apps.cv, apps.cv_lab)
# ---------------------------------------------------------------------------
# Локальный агент камер (отдельная машина у камеры) ↔ сервер: общий секрет.
CAMERA_AGENT_TOKEN = env_secret("CAMERA_AGENT_TOKEN")
CAMERA_AGENT_URL = env("CAMERA_AGENT_URL", default="")
# Демонстрационная (mock) камера в списке обнаруженных устройств
CAMERA_AGENT_ALLOW_MOCK = env.bool("CAMERA_AGENT_ALLOW_MOCK", default=True)
# Живая запись: поток записи принадлежит процессу, принявшему start; stop из
# другого процесса передаётся владельцу и ждёт итог не дольше этого времени
# (apps/cameras/recording_owner.py).
RECORDING_OWNER_WATCHER = True
RECORDING_STOP_WAIT_SEC = env.int("RECORDING_STOP_WAIT_SEC", default=15)

# Загрузки: файлы крупнее порога пишутся на диск, а не в память (видео, облака точек)
DATA_UPLOAD_MAX_MEMORY_SIZE = env.int("DATA_UPLOAD_MAX_MEMORY_SIZE", default=10 * 1024 * 1024)
FILE_UPLOAD_MAX_MEMORY_SIZE = env.int("FILE_UPLOAD_MAX_MEMORY_SIZE", default=5 * 1024 * 1024)

# Параметры инференса по умолчанию (переопределяются в ModelVersion.config_json)
CV_DEFAULT_CONFIDENCE = env.float("CV_DEFAULT_CONFIDENCE", default=0.25)
CV_DEFAULT_IOU = env.float("CV_DEFAULT_IOU", default=0.45)
# Признак возможного недосчёта: модель отдаёт рамки от CV_CANDIDATE_SCORE, считаются
# только рамки от CV_DEFAULT_CONFIDENCE; если доля слабых кандидатов в сессии не
# меньше CV_UNDERCOUNT_WARN_SHARE, проверяющий видит предупреждение (docs/CV.md, 3.2).
CV_CANDIDATE_SCORE = env.float("CV_CANDIDATE_SCORE", default=0.05)
CV_UNDERCOUNT_WARN_SHARE = env.float("CV_UNDERCOUNT_WARN_SHARE", default=0.15)
CV_DEFAULT_TRACKER_IOU = env.float("CV_DEFAULT_TRACKER_IOU", default=0.3)
CV_DEFAULT_TRACKER_MAX_MISSING = env.int("CV_DEFAULT_TRACKER_MAX_MISSING", default=5)
CV_DEFAULT_INPUT_SIZE = env.int("CV_DEFAULT_INPUT_SIZE", default=640)
CV_DEFAULT_FRAME_SKIP = env.int("CV_DEFAULT_FRAME_SKIP", default=1)
CV_DEFAULT_TARGET_FPS = env.int("CV_DEFAULT_TARGET_FPS", default=10)
# Подсчёт на линии: минимальная длина трека и пауза после засчитанного пересечения
CV_DEFAULT_MIN_TRACK_LENGTH = env.int("CV_DEFAULT_MIN_TRACK_LENGTH", default=3)
CV_DEFAULT_CROSS_COOLDOWN_FRAMES = env.int("CV_DEFAULT_CROSS_COOLDOWN_FRAMES", default=15)

# Загрузка видео
CV_VIDEO_MAX_SIZE_MB = env.int("CV_VIDEO_MAX_SIZE_MB", default=2048)
CV_VIDEO_ALLOWED_FORMATS = env.list("CV_VIDEO_ALLOWED_FORMATS",
                                    default=["mp4", "avi", "mov", "mkv", "webm", "m4v"])
CV_VIDEO_ALLOWED_MIME_PREFIXES = env.list("CV_VIDEO_ALLOWED_MIME_PREFIXES", default=["video/"])
CV_VIDEO_RETENTION_DAYS = env.int("CV_VIDEO_RETENTION_DAYS", default=30)
CV_DIFFICULT_FRAMES_DIR = env.str("CV_DIFFICULT_FRAMES_DIR", default="cv_difficult_frames")
CV_UPLOADED_VIDEOS_DIR = env.str("CV_UPLOADED_VIDEOS_DIR", default="cv_uploaded_videos")
CV_OVERLAY_PREVIEWS_DIR = env.str("CV_OVERLAY_PREVIEWS_DIR", default="cv_overlay_previews")
CV_DISK_FREE_THRESHOLD_PCT = env.int("CV_DISK_FREE_THRESHOLD_PCT", default=10)
CV_CAMERA_OFFLINE_AFTER_SEC = env.int("CV_CAMERA_OFFLINE_AFTER_SEC", default=300)

REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"].update({
    "cv_video_upload": env("CV_THROTTLE_VIDEO_UPLOAD", default="20/hour"),
    "cv_video_process": env("CV_THROTTLE_VIDEO_PROCESS", default="60/hour"),
    "cv_streaming": env("CV_THROTTLE_STREAMING", default="120/minute"),
})

# Лаборатория CV: датасеты, прогоны, обучение и дообучение
CV_LAB_MEDIA_ROOT = env.str("CV_LAB_MEDIA_ROOT", default="cv_lab")
# MLflow — файловое хранилище в томе media (только в образе обучения)
CV_LAB_MLFLOW_TRACKING_URI = env.str(
    "CV_LAB_MLFLOW_TRACKING_URI", default=f"file://{(MEDIA_ROOT / 'cv_lab' / 'mlflow').as_posix()}",
)
CV_LAB_ENABLE_FIFTYONE = env.bool("CV_LAB_ENABLE_FIFTYONE", default=False)
CV_LAB_QUEUE_NAME = env.str("CV_LAB_QUEUE_NAME", default="cv_lab")
CV_LAB_TRAINING_QUEUE_NAME = env.str("CV_LAB_TRAINING_QUEUE_NAME", default="cv_lab_training")

# ---------------------------------------------------------------------------
# Backup
# ---------------------------------------------------------------------------
BACKUP_DIR = env("BACKUP_DIR", default=str(BASE_DIR / "backups"))
BACKUP_KEEP_DAYS = env.int("BACKUP_KEEP_DAYS", default=7)
# Пароль шифрования бэкапов (пусто — без шифрования). ХРАНИТЕ ОТДЕЛЬНО от
# бэкапов: без него восстановление невозможно
BACKUP_PASSPHRASE = env_secret("BACKUP_PASSPHRASE")
# Сколько еженедельных базовых копий (pg_basebackup) хранить
BASE_BACKUP_KEEP = env.int("BASE_BACKUP_KEEP", default=2)

# Ретенция журналов, дни (apps/monitoring/tasks/retention.py)
SYNC_LOG_RETENTION_DAYS = env.int("SYNC_LOG_RETENTION_DAYS", default=180)
NOTIFICATION_RETENTION_DAYS = env.int("NOTIFICATION_RETENTION_DAYS", default=180)
OUTBOX_RETENTION_DAYS = env.int("OUTBOX_RETENTION_DAYS", default=365)
AUDIT_RETENTION_DAYS = env.int("AUDIT_RETENTION_DAYS", default=1095)

# ---------------------------------------------------------------------------
# Email (Notifications)
# ---------------------------------------------------------------------------
EMAIL_BACKEND = env("EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = env("EMAIL_HOST", default="localhost")
EMAIL_PORT = env.int("EMAIL_PORT", default=587)
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=True)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="farmtrack@localhost")

# ---------------------------------------------------------------------------
# Объектное хранилище — SeaweedFS S3 gateway.
# MinIO-ветка мертва с 12/2025 → переход на SeaweedFS (Apache 2.0).
# Старые ключи MINIO_* оставлены как алиасы для обратной совместимости .env.
# ---------------------------------------------------------------------------
S3_ENDPOINT = env("S3_ENDPOINT", default=env("MINIO_ENDPOINT", default="seaweedfs:8333"))
S3_ACCESS_KEY = env("S3_ACCESS_KEY", default=env("MINIO_ACCESS_KEY", default=""))
S3_SECRET_KEY = env("S3_SECRET_KEY", default=env("MINIO_SECRET_KEY", default=""))
S3_BUCKET = env("S3_BUCKET", default=env("MINIO_BUCKET", default="farm-media"))
S3_USE_SSL = env.bool("S3_USE_SSL", default=env.bool("MINIO_USE_SSL", default=False))

# Алиасы для старых env-файлов
MINIO_ENDPOINT = S3_ENDPOINT
MINIO_ACCESS_KEY = S3_ACCESS_KEY
MINIO_SECRET_KEY = S3_SECRET_KEY
MINIO_BUCKET = S3_BUCKET
MINIO_USE_SSL = S3_USE_SSL

# Django 5.1+ не читает DEFAULT_FILE_STORAGE — только STORAGES
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
if MINIO_ENABLED and S3_ACCESS_KEY:
    STORAGES["default"] = {"BACKEND": "storages.backends.s3.S3Storage"}
    AWS_QUERYSTRING_EXPIRE = 300  # ссылки на файлы живут 5 минут (выдаются после проверки прав)
    AWS_S3_ENDPOINT_URL = f"{'https' if S3_USE_SSL else 'http'}://{S3_ENDPOINT}"
    AWS_ACCESS_KEY_ID = S3_ACCESS_KEY
    AWS_SECRET_ACCESS_KEY = S3_SECRET_KEY
    AWS_STORAGE_BUCKET_NAME = S3_BUCKET
    AWS_S3_FILE_OVERWRITE = False
    AWS_DEFAULT_ACL = None
    AWS_QUERYSTRING_AUTH = True
    AWS_S3_ADDRESSING_STYLE = "path"  # SeaweedFS S3 gateway требует path-style
    AWS_S3_SIGNATURE_VERSION = "s3v4"

# ---------------------------------------------------------------------------
# Security hardening — базовые настройки для всех окружений
# ---------------------------------------------------------------------------
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
# Сессия веб-интерфейса: 12 часов (смена), выход при закрытии браузера не требуется
SESSION_COOKIE_AGE = env.int("SESSION_COOKIE_AGE", default=12 * 3600)
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_HTTPONLY = True
