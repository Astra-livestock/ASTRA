"""
Еженедельная базовая копия PostgreSQL (pg_basebackup) — основа восстановления
на момент времени (PITR) вместе с WAL-архивом.

Без базовой копии WAL-архив бесполезен: восстановить можно только из
ежедневного pg_dump (потеря до суток). С базовой копией и непрерывным архивом
WAL — на любой момент после её создания (процедура: docs/RUNBOOK.md).

Хранение: BASE_BACKUP_KEEP (по умолчанию 2) последних копий. Сегменты WAL старше
начала самой старой хранимой копии больше не нужны — их имя записывается в
/backups/.wal_keep_from, и postgres/archive_wal.sh удаляет более старые.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import structlog
from celery import shared_task
from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext

from .backup import BackupError, encrypt_if_configured, notify_backup_failure

logger = structlog.get_logger(__name__)

START_RE = re.compile(r"write-ahead log start point: ([0-9A-F]+)/([0-9A-F]+) on timeline (\d+)", re.I)
WAL_SEGMENT_BYTES = 16 * 1024 * 1024


def lsn_to_wal_name(lsn_hi: str, lsn_lo: str, timeline: int) -> str:
    """Имя WAL-сегмента, содержащего LSN (сегменты по 16 МБ)."""
    hi, lo = int(lsn_hi, 16), int(lsn_lo, 16)
    return f"{timeline:08X}{hi:08X}{lo // WAL_SEGMENT_BYTES:08X}"


def _start_wal(backup_path: Path, stderr: str) -> str | None:
    """Начальный WAL-сегмент копии: из backup_manifest (WAL-Ranges), иначе из вывода -v."""
    import json

    manifest = backup_path / "backup_manifest"
    if manifest.exists():
        ranges = json.loads(manifest.read_text(encoding="utf-8")).get("WAL-Ranges") or []
        if ranges:
            hi, lo = ranges[0]["Start-LSN"].split("/")
            return lsn_to_wal_name(hi, lo, int(ranges[0]["Timeline"]))
    match = START_RE.search(stderr)
    if match:
        return lsn_to_wal_name(match.group(1), match.group(2), int(match.group(3)))
    return None


def take_base_backup(backup_dir: str, timestamp: str) -> Path:
    db = settings.DATABASES["default"]
    target = Path(backup_dir) / f"base_{timestamp}"
    tmp = target.with_name(target.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    env = {**os.environ, "PGPASSWORD": db["PASSWORD"]}
    cmd = [
        "pg_basebackup", "-h", db["HOST"], "-p", str(db["PORT"]), "-U", db["USER"],
        "-D", str(tmp), "-Ft", "-z", "-X", "none", "-c", "fast", "-v",
    ]
    result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=6 * 3600)
    if result.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        raise BackupError(gettext('pg_basebackup завершился с кодом {returncode}: {strip}').format(returncode=result.returncode, strip=result.stderr.strip()[:500]))
    start_wal = _start_wal(tmp, result.stderr)
    if not start_wal or not (tmp / "base.tar.gz").exists():
        shutil.rmtree(tmp, ignore_errors=True)
        raise BackupError(gettext("pg_basebackup не создал base.tar.gz или не удалось определить начальный WAL"))
    (tmp / "START_WAL").write_text(start_wal)
    for archive in tmp.glob("*.tar.gz"):
        encrypt_if_configured(archive)
    os.replace(tmp, target)
    return target


def apply_retention(backup_dir: str, keep: int) -> str | None:
    """Оставить keep последних копий; вернуть начальный WAL самой старой из них."""
    bases = sorted(p for p in Path(backup_dir).glob("base_*") if p.is_dir() and not p.name.endswith(".tmp"))
    for old in bases[:-keep] if len(bases) > keep else []:
        shutil.rmtree(old, ignore_errors=True)
        logger.info("base_backup_removed", path=str(old))
    kept = bases[-keep:]
    if not kept or not (kept[0] / "START_WAL").exists():
        return None
    keep_from = (kept[0] / "START_WAL").read_text().strip()
    marker = Path(backup_dir) / ".wal_keep_from"
    tmp_marker = marker.with_name(marker.name + ".tmp")
    tmp_marker.write_text(keep_from)
    os.replace(tmp_marker, marker)
    return keep_from


@shared_task(name="apps.monitoring.tasks.weekly_base_backup", bind=True, max_retries=1, default_retry_delay=1800)
def weekly_base_backup(self):
    backup_dir = settings.BACKUP_DIR
    os.makedirs(backup_dir, exist_ok=True)
    timestamp = timezone.localtime().strftime("%Y%m%d_%H%M%S")
    try:
        target = take_base_backup(backup_dir, timestamp)
    except (BackupError, OSError, subprocess.TimeoutExpired) as exc:
        logger.error("base_backup_failed", error=str(exc), exc_info=True)
        if self.request.retries >= self.max_retries:
            notify_backup_failure(gettext("базовая копия (pg_basebackup): {error}").format(error=exc))
            raise
        raise self.retry(exc=exc) from exc
    keep_from = apply_retention(backup_dir, int(getattr(settings, "BASE_BACKUP_KEEP", 2)))
    logger.info("base_backup_completed", path=str(target), wal_keep_from=keep_from)
    return {"path": str(target), "wal_keep_from": keep_from}
