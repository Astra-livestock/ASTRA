"""
Мониторинг и оповещения (.full-review OPS-H4, OPS-L8).

Раньше сбой бэкапа, WAL-архивации, остановка Celery или переполнение диска
проходили незамеченными. Задача system_health_check (каждые 15 минут)
проверяет ключевые признаки и уведомляет администраторов — не чаще одного
раза в сутки по каждой проблеме, чтобы не засыпать сообщениями.

heartbeat (каждую минуту) подтверждает, что планировщик (beat) и воркер живы:
beat ставит задачу, воркер её выполняет и записывает время в кэш.
"""
import os
import shutil
import ssl
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import structlog
from celery import shared_task
from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.utils import timezone
from django.utils.translation import gettext

logger = structlog.get_logger(__name__)

HEARTBEAT_KEY = "monitoring:heartbeat"
ALERT_REPEAT_SECONDS = 24 * 3600


@shared_task(name="apps.monitoring.tasks.heartbeat")
def heartbeat():
    cache.set(HEARTBEAT_KEY, timezone.now().isoformat(), 3600)


def heartbeat_age_seconds() -> float | None:
    raw = cache.get(HEARTBEAT_KEY)
    if not raw:
        return None
    return (timezone.now() - datetime.fromisoformat(raw)).total_seconds()


# --- отдельные проверки: возвращают текст проблемы или None ------------------

def check_disk(path: str, min_free_percent: int) -> str | None:
    if not os.path.isdir(path):
        return None
    usage = shutil.disk_usage(path)
    free = usage.free * 100 / usage.total
    if free < min_free_percent:
        return f"Мало места на диске ({path}): свободно {free:.0f}% ({usage.free // 2**30} ГБ)."
    return None


def check_backup_freshness(backup_dir: str, max_age_hours: int) -> str | None:
    dumps = sorted(
        [*Path(backup_dir).glob("farmdb_*.dump"), *Path(backup_dir).glob("farmdb_*.dump.enc")],
        key=lambda p: p.stat().st_mtime,
    )
    if not dumps:
        return "Нет ни одного бэкапа базы данных."
    age = (time.time() - dumps[-1].stat().st_mtime) / 3600
    if age > max_age_hours:
        return f"Последний бэкап базы сделан {age:.0f} ч назад ({dumps[-1].name})."
    return None


def check_base_backup_freshness(backup_dir: str, max_age_days: int = 8) -> str | None:
    """Еженедельная базовая копия (PITR, OPS-M9): без неё WAL-архив бесполезен."""
    bases = sorted(p for p in Path(backup_dir).glob("base_*") if p.is_dir() and not p.name.endswith(".tmp"))
    if not bases:
        return ("Нет базовой копии pg_basebackup — восстановление на момент времени недоступно. "
                "Создайте: docker compose exec web python manage.py shell -c "
                "\"from apps.monitoring.tasks import weekly_base_backup; weekly_base_backup()\"")
    age = (time.time() - bases[-1].stat().st_mtime) / 86400
    if age > max_age_days:
        return f"Последняя базовая копия сделана {age:.0f} дн. назад ({bases[-1].name})."
    return None


def check_wal_archiver() -> str | None:
    if connection.vendor != "postgresql":
        return None
    with connection.cursor() as cur:
        cur.execute("SELECT archived_count, failed_count, last_archived_time, last_failed_time FROM pg_stat_archiver")
        archived, failed, last_ok, last_fail = cur.fetchone()
        cur.execute("SHOW archive_mode")
        mode = cur.fetchone()[0]
    if mode != "on":
        return None
    if last_fail and (last_ok is None or last_fail > last_ok):
        return f"Архивация WAL не работает (неудачных попыток: {failed}). Проверьте: docker compose logs db."
    return None


def check_heartbeat(max_age_seconds: int = 600) -> str | None:
    age = heartbeat_age_seconds()
    if age is None or age > max_age_seconds:
        return "Фоновые задачи не выполняются (нет сигнала от планировщика/воркера Celery)."
    return None


def check_vetis_backlog(max_pending_hours: int = 48) -> str | None:
    if not getattr(settings, "HERRIOT_ENABLED", False):
        return None
    from apps.integration.models import OutboxEvent

    stale = OutboxEvent.objects.filter(
        status__in=[OutboxEvent.EventStatus.PENDING, OutboxEvent.EventStatus.FAILED],
        created_at__lt=timezone.now() - timedelta(hours=max_pending_hours),
    ).count()
    if stale:
        return f"{stale} событий не отправлены в ВетИС дольше {max_pending_hours} ч."
    return None


def check_tls_certificate(host: str, port: int = 443, warn_days: int = 21) -> str | None:
    if not host:
        return None
    try:
        pem = ssl.get_server_certificate((host, port), timeout=5)
    except (TimeoutError, OSError):
        return None  # nginx недоступен из этого окружения (dev) — не тревога
    result = subprocess.run(["openssl", "x509", "-enddate", "-noout"], input=pem,
                            capture_output=True, text=True, timeout=10)
    if result.returncode != 0:
        return None
    # openssl печатает время в GMT: «Nov 11 03:18:28 2028 GMT»
    not_after = datetime.strptime(result.stdout.strip().split("=", 1)[1], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
    days = (not_after - datetime.now(UTC)).days
    if days < warn_days:
        return f"TLS-сертификат истекает через {days} дн. ({not_after:%d.%m.%Y}). Обновите nginx/certs."
    return None


def check_insecure_defaults() -> str | None:
    if getattr(settings, "DEBUG", False):
        return None
    from apps.monitoring.checks import insecure_defaults

    found = insecure_defaults()
    return " ".join(found) if found else None


def collect_problems() -> dict[str, str]:
    checks: dict[str, Callable[[], str | None]] = {
        "disk_backups": lambda: check_disk(settings.BACKUP_DIR, 15),
        "disk_media": lambda: check_disk(str(settings.MEDIA_ROOT), 15),
        "backup_age": lambda: check_backup_freshness(settings.BACKUP_DIR, 30),
        "base_backup_age": lambda: check_base_backup_freshness(settings.BACKUP_DIR),
        "wal": check_wal_archiver,
        "heartbeat": check_heartbeat,
        "vetis_backlog": check_vetis_backlog,
        "tls": lambda: check_tls_certificate(getattr(settings, "TLS_CHECK_HOST", "")),
        "insecure_defaults": check_insecure_defaults,
    }
    problems = {}
    for name, check in checks.items():
        try:
            problem = check()
        except Exception as exc:  # сбой одной проверки не должен отключать остальные
            logger.error("health_check_failed", check=name, error=str(exc), exc_info=True)
            problem = f"Проверка «{name}» завершилась ошибкой: {type(exc).__name__}"
        if problem:
            problems[name] = problem
    return problems


@shared_task(name="apps.monitoring.tasks.system_health_check")
def system_health_check():
    from apps.accounts.models import User
    from apps.notifications.services import create_notification

    problems = collect_problems()
    for name, text in problems.items():
        logger.warning("system_problem", check=name, problem=text)
        if not cache.add(f"monitoring:alerted:{name}", 1, ALERT_REPEAT_SECONDS):
            continue  # уже уведомляли в последние сутки
        for admin in User.objects.filter(role="admin", is_active=True).select_related("tenant"):
            create_notification(
                user=admin, title=gettext("Проблема сервера АСТРА"), message=text,
                notification_type="system", tenant=admin.tenant,
            )
    all_checks = {"disk_backups", "disk_media", "backup_age", "base_backup_age", "wal", "heartbeat",
                  "vetis_backlog", "tls", "insecure_defaults"}
    for name in all_checks - set(problems):
        cache.delete(f"monitoring:alerted:{name}")  # проблема ушла — при повторе уведомим снова
    return problems
