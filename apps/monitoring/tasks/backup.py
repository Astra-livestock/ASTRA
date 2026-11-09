import os
import subprocess
from datetime import datetime

import structlog
from celery import shared_task
from django.conf import settings

logger = structlog.get_logger(__name__)


# Явное имя: без него Celery зарегистрирует задачу как
# "apps.monitoring.tasks.backup.daily_backup", а CELERY_BEAT_SCHEDULE шлёт
# "apps.monitoring.tasks.daily_backup" → worker отвергает её как unregistered.
@shared_task(name="apps.monitoring.tasks.daily_backup", bind=True, max_retries=2, default_retry_delay=300)
def daily_backup(self):
    """
    pg_dump ежедневный бекап (§9, Celery Beat).
    Файл: /backups/farmdb_YYYYMMDD_HHMMSS.dump
    """
    backup_dir = getattr(settings, "BACKUP_DIR", "/backups")
    os.makedirs(backup_dir, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"farmdb_{timestamp}.dump"
    filepath = os.path.join(backup_dir, filename)

    db = settings.DATABASES["default"]

    env = os.environ.copy()
    env["PGPASSWORD"] = db["PASSWORD"]

    cmd = [
        "pg_dump",
        "-h", db["HOST"],
        "-p", str(db["PORT"]),
        "-U", db["USER"],
        "-Fc",  # custom format — сжатый, поддерживает pg_restore
        "-f", filepath,
        db["NAME"],
    ]

    try:
        result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=600)
        if result.returncode != 0:
            logger.error("backup_failed", stderr=result.stderr)
            raise self.retry(exc=RuntimeError(result.stderr))

        size = os.path.getsize(filepath)
        logger.info("backup_completed", file=filepath, size_bytes=size)

        # Удаляем бекапы старше 7 дней
        _cleanup_old_backups(backup_dir, keep_days=7)

        return {"file": filepath, "size": size}

    except subprocess.TimeoutExpired:
        logger.error("backup_timeout")
        raise self.retry(exc=RuntimeError("pg_dump timeout"))


def _cleanup_old_backups(backup_dir: str, keep_days: int = 7):
    """Удалить бекапы старше keep_days."""
    import time

    cutoff = time.time() - (keep_days * 86400)
    for f in os.listdir(backup_dir):
        if not f.startswith("farmdb_") or not f.endswith(".dump"):
            continue
        fpath = os.path.join(backup_dir, f)
        if os.path.getmtime(fpath) < cutoff:
            os.remove(fpath)
            logger.info("backup_removed", file=fpath)
