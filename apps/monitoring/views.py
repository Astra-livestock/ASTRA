import socket

import structlog
from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.utils.translation import gettext_lazy
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

logger = structlog.get_logger(__name__)


@extend_schema(responses={200: OpenApiTypes.OBJECT, 503: OpenApiTypes.OBJECT},
               summary=gettext_lazy("Состояние сервисов (без входа)"), auth=[])
class HealthCheckView(APIView):
    """
    Проверка состояния сервисов: база, кэш, Celery (+ S3 при MINIO_ENABLED).
    GET /api/health/ — проверяет все активные сервисы.
    Публичный endpoint для мониторинга и load balancer.
    """

    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        checks = {}

        checks["db"] = self._check_db()
        checks["redis"] = self._check_redis()
        checks["celery"] = self._check_celery()

        if getattr(settings, "MINIO_ENABLED", False):
            checks["minio"] = self._check_minio()

        if getattr(settings, "MQTT_ENABLED", False):
            checks["mosquitto"] = self._check_mosquitto()

        healthy = all(
            r["status"] in ("ok", "skipped") for r in checks.values()
        )

        return Response(
            {
                "status": "healthy" if healthy else "unhealthy",
                "checks": checks,
            },
            status=200 if healthy else 503,
        )

    def _check_db(self):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
            return {"status": "ok"}
        except Exception as e:
            logger.error("health_check_db_failed", error=str(e), exc_info=True)
            return {"status": "error", "detail": "database unreachable"}

    def _check_redis(self):
        try:
            cache.set("health_check", "ok", timeout=5)
            value = cache.get("health_check")
            if value == "ok":
                return {"status": "ok"}
            return {"status": "error", "detail": "cache read/write failed"}
        except Exception as e:
            logger.error("health_check_redis_failed", error=str(e), exc_info=True)
            return {"status": "error", "detail": "cache unreachable"}

    def _check_mosquitto(self):
        """Брокер MQTT принимает TCP-соединения (без входа: достаточно для liveness)."""
        try:
            with socket.create_connection((settings.MQTT_BROKER_HOST, settings.MQTT_BROKER_PORT), timeout=2):
                return {"status": "ok"}
        except OSError as e:
            logger.error("health_check_mosquitto_failed", error=str(e), exc_info=True)
            return {"status": "error", "detail": "mqtt broker unreachable"}

    CELERY_CHECK_TTL = 30

    def _check_celery(self):
        """
        inspect().ping() ждёт ответа воркеров до 3 с и занимает sync-воркер
        gunicorn. Публичный endpoint без кэша позволял положить сайт частыми
        запросами: результат кэшируется на 30 с.
        """
        cached = cache.get("health:celery")
        if cached is not None:
            return cached
        result = self._ping_celery()
        # Сбой кэшируем коротко: воркер мог только что перезапуститься
        ttl = self.CELERY_CHECK_TTL if result.get("status") == "ok" else 5
        try:
            cache.set("health:celery", result, ttl)
        except Exception:  # недоступность Redis уже видна в проверке redis этого же ответа
            logger.warning("health_celery_cache_failed", exc_info=True)
        return result

    def _ping_celery(self):
        # Свежий heartbeat (задача beat → worker раз в минуту) — без ожидания
        from apps.monitoring.tasks.health import heartbeat_age_seconds

        age = heartbeat_age_seconds()
        if age is not None and age < 180:
            return {"status": "ok", "heartbeat_age_s": int(age)}
        try:
            from config.celery import app
            inspect = app.control.inspect(timeout=3.0)
            ping = inspect.ping()
            if ping:
                return {"status": "ok", "workers": len(ping)}
            return {"status": "warning", "detail": "no workers responded"}
        except Exception as e:
            logger.error("health_check_celery_failed", error=str(e), exc_info=True)
            return {"status": "error", "detail": "celery unreachable"}

    def _check_minio(self):
        try:
            import boto3
            endpoint = getattr(settings, "MINIO_ENDPOINT", "minio:9000")
            use_ssl = getattr(settings, "MINIO_USE_SSL", False)
            s3 = boto3.client(
                "s3",
                endpoint_url=f"{'https' if use_ssl else 'http'}://{endpoint}",
                aws_access_key_id=getattr(settings, "MINIO_ACCESS_KEY", ""),
                aws_secret_access_key=getattr(settings, "MINIO_SECRET_KEY", ""),
            )
            s3.list_buckets()
            return {"status": "ok"}
        except ImportError:
            return {"status": "warning", "detail": "boto3 not installed"}
        except Exception as e:
            logger.error("health_check_minio_failed", error=str(e), exc_info=True)
            return {"status": "error", "detail": "s3 unreachable"}


@extend_schema(responses=OpenApiTypes.OBJECT, summary=gettext_lazy("Живость процесса (healthcheck контейнера)"), auth=[])
class LivenessView(APIView):
    """
    Лёгкий liveness probe для docker-healthcheck.
    Не требует аутентификации, не дёргает сервисы.
    """

    permission_classes = []
    authentication_classes = []

    def get(self, request):
        return Response({"status": "alive"})
