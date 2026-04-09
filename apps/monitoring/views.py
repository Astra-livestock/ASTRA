import structlog
from django.conf import settings
from django.core.cache import cache
from django.db import connection
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

logger = structlog.get_logger(__name__)


class HealthCheckView(APIView):
    """
    Phase-aware health check (§10.1).
    GET /api/health/ — проверяет все активные сервисы.
    Доступен без аутентификации.
    """

    permission_classes = [AllowAny]

    def get(self, request):
        checks = {}
        healthy = True

        # PostgreSQL — always (Phase 0+)
        checks["db"] = self._check_db()

        # Redis — always (Phase 0+)
        checks["redis"] = self._check_redis()

        # Celery — always (Phase 0+)
        checks["celery"] = self._check_celery()

        # MinIO — Phase 2+ (TABLE 22: S3 ListBuckets)
        if getattr(settings, "MINIO_ENABLED", False):
            checks["minio"] = self._check_minio()

        # Mosquitto — Phase 3+
        if getattr(settings, "MQTT_ENABLED", False):
            checks["mosquitto"] = {"status": "skipped", "detail": "Phase 3+"}

        # Channels — Phase 3+
        if getattr(settings, "CHANNELS_ENABLED", False):
            checks["channels"] = {"status": "skipped", "detail": "Phase 3+"}

        for name, result in checks.items():
            if result["status"] != "ok" and result["status"] != "skipped":
                healthy = False

        status_code = 200 if healthy else 503
        return Response(
            {"status": "healthy" if healthy else "unhealthy", "checks": checks},
            status=status_code,
        )

    def _check_db(self):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
            return {"status": "ok"}
        except Exception as e:
            logger.error("health_check_db_failed", error=str(e))
            return {"status": "error", "detail": str(e)}

    def _check_redis(self):
        try:
            cache.set("health_check", "ok", timeout=5)
            value = cache.get("health_check")
            if value == "ok":
                return {"status": "ok"}
            return {"status": "error", "detail": "Redis read/write failed"}
        except Exception as e:
            logger.error("health_check_redis_failed", error=str(e))
            return {"status": "error", "detail": str(e)}

    def _check_celery(self):
        try:
            from config.celery import app
            inspect = app.control.inspect(timeout=3.0)
            ping = inspect.ping()
            if ping:
                return {"status": "ok", "workers": len(ping)}
            return {"status": "warning", "detail": "No workers responded"}
        except Exception as e:
            logger.error("health_check_celery_failed", error=str(e))
            return {"status": "error", "detail": str(e)}

    def _check_minio(self):
        """MinIO health check — S3 ListBuckets (TABLE 22)."""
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
            logger.error("health_check_minio_failed", error=str(e))
            return {"status": "error", "detail": str(e)}
