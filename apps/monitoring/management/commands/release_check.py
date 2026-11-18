"""
Приёмка версии после обновления (scripts/deploy.sh): код 0, только если
работают обязательные службы и фоновый исполнитель реально выполняет задания.

1. Проверки /api/health/: база, Redis, ответ воркеров Celery, S3 и MQTT,
   если включены.
2. Контрольное задание: heartbeat ставится в очередь, и команда ждёт, пока
   воркер запишет новую отметку времени (без опоры на хранилище результатов).

    docker compose exec web python manage.py release_check --timeout 90

Release acceptance after an update: exit code 0 only if the required services
work and the background worker actually executes a control task.
"""
import sys
import time

from django.core.cache import cache
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.monitoring.tasks.health import HEARTBEAT_KEY, heartbeat
from apps.monitoring.views import HealthCheckView


class Command(BaseCommand):
    help = "Проверить службы и выполнение контрольного задания Celery после обновления"

    def add_arguments(self, parser):
        parser.add_argument("--timeout", type=int, default=90, help="Сколько секунд ждать контрольное задание")

    def handle(self, *args, **opts):
        view = HealthCheckView()
        cache.delete("health:celery")  # свежий ответ воркеров, не из кэша
        checks = {"db": view._check_db(), "redis": view._check_redis(), "celery": view._check_celery()}
        from django.conf import settings

        if getattr(settings, "MINIO_ENABLED", False):
            checks["minio"] = view._check_minio()
        if getattr(settings, "MQTT_ENABLED", False):
            checks["mosquitto"] = view._check_mosquitto()
        failed = {k: v for k, v in checks.items() if v.get("status") not in ("ok", "skipped")}
        if failed:
            self.stderr.write(f"FAIL: службы {failed}")
            sys.exit(1)

        started = timezone.now().isoformat()
        heartbeat.delay()
        deadline = time.monotonic() + opts["timeout"]
        while time.monotonic() < deadline:
            mark = cache.get(HEARTBEAT_KEY)
            if mark and mark >= started:
                self.stdout.write(f"OK: службы {sorted(checks)}, контрольное задание выполнено")
                return
            time.sleep(1)
        self.stderr.write(f"FAIL: контрольное задание не выполнено за {opts['timeout']} с")
        sys.exit(1)
