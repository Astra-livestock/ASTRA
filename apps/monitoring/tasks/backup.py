"""
Ежедневный бэкап (Celery Beat, 02:00): база PostgreSQL + пользовательские файлы.

Гарантии:
  * дамп пишется во временный файл, проверяется `pg_restore --list` и только
    потом получает рабочее имя farmdb_*.dump — обрезанный/битый файл никогда
    не выглядит как удачный бэкап;
  * рядом сохраняется архив media (вложения, фото) — без него восстановление
    базы оставило бы ссылки на несуществующие файлы;
  * окончательный сбой (после повторов) → уведомление администраторам и
    исключение в логе Celery; старые бэкапы при сбое не удаляются;
  * хранение: BACKUP_KEEP_DAYS (по умолчанию 7). Копирование вне сервера —
    scripts/export_backups.sh (см. docs/DEPLOYMENT.md → «Бэкапы и восстановление»).
"""
import os
import subprocess
import tarfile
from pathlib import Path

import structlog
from celery import shared_task
from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext

logger = structlog.get_logger(__name__)

# Каталоги media, которые не нужно бэкапить (временные файлы)
MEDIA_EXCLUDE = ("pdfs", "imports")


class BackupError(RuntimeError):
    pass


def _pg_env():
    db = settings.DATABASES["default"]
    env = os.environ.copy()
    env["PGPASSWORD"] = db["PASSWORD"]
    return db, env


def encrypt_if_configured(path: Path) -> Path:
    """
    Шифрование бэкапа: при заданном BACKUP_PASSPHRASE файл
    шифруется AES-256-CBC (openssl, PBKDF2) в <имя>.enc, исходник удаляется.
    Расшифровка: scripts/restore.sh (сам) или вручную
        openssl enc -d -aes-256-cbc -pbkdf2 -pass env:BACKUP_PASSPHRASE -in X.enc -out X
    Без пароля файл остаётся как есть (как раньше).
    """
    passphrase = getattr(settings, "BACKUP_PASSPHRASE", "")
    if not passphrase:
        return path
    target = path.with_name(path.name + ".enc")
    tmp = target.with_name(target.name + ".tmp")
    env = {**os.environ, "BACKUP_PASSPHRASE": passphrase}
    result = subprocess.run(
        ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-salt",
         "-pass", "env:BACKUP_PASSPHRASE", "-in", str(path), "-out", str(tmp)],
        env=env, capture_output=True, text=True, timeout=1800,
    )
    if result.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise BackupError(gettext('Не удалось зашифровать резервную копию: {strip}').format(strip=result.stderr.strip()[:300]))
    os.replace(tmp, target)
    path.unlink()
    return target


def dump_database(backup_dir: str, timestamp: str) -> Path:
    """pg_dump → .tmp → проверка → farmdb_<ts>.dump. Возвращает путь."""
    db, env = _pg_env()
    final = Path(backup_dir) / f"farmdb_{timestamp}.dump"
    tmp = final.with_suffix(".dump.tmp")
    cmd = [
        "pg_dump", "-h", db["HOST"], "-p", str(db["PORT"]), "-U", db["USER"],
        "-Fc", "-f", str(tmp), db["NAME"],
    ]
    try:
        result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=1800)
        if result.returncode != 0:
            raise BackupError(gettext('pg_dump завершился с кодом {returncode}: {strip}').format(returncode=result.returncode, strip=result.stderr.strip()[:500]))
        verify = subprocess.run(["pg_restore", "--list", str(tmp)], capture_output=True, text=True, timeout=300)
        if verify.returncode != 0 or "TABLE DATA" not in verify.stdout:
            raise BackupError(gettext('Дамп не прошёл проверку pg_restore --list: {strip}').format(strip=verify.stderr.strip()[:500]))
        os.replace(tmp, final)
        return encrypt_if_configured(final)
    except subprocess.TimeoutExpired as exc:
        raise BackupError(gettext('pg_dump: превышено время ожидания ({timeout} с)').format(timeout=exc.timeout)) from exc
    finally:
        if tmp.exists():
            tmp.unlink()


def _storage_files(storage, prefix: str = ""):
    """Все файлы нелокального хранилища (S3) рекурсивно: пути относительно корня."""
    dirs, files = storage.listdir(prefix)
    for name in files:
        yield f"{prefix}{name}"
    for d in dirs:
        if not prefix and d in MEDIA_EXCLUDE:
            continue
        yield from _storage_files(storage, f"{prefix}{d}/")


def archive_media(backup_dir: str, timestamp: str) -> Path | None:
    """tar.gz пользовательских файлов (без временных PDF/импортов).

    Включает и локальный MEDIA_ROOT, и объекты хранилища, если оно не локальное
    (S3): без них внешняя копия не восстановила бы вложения и фото. Архив
    раскладывается в media/ одинаково для обоих профилей; после восстановления
    в профиле S3 файлы возвращает в хранилище upload_media_to_storage.
    """
    from django.core.files.storage import FileSystemStorage, default_storage

    media_root = Path(settings.MEDIA_ROOT)
    remote = not isinstance(default_storage, FileSystemStorage)
    if not media_root.is_dir() and not remote:
        return None
    final = Path(backup_dir) / f"media_{timestamp}.tar.gz"
    tmp = final.with_suffix(".gz.tmp")

    def _filter(info):
        top = info.name.split("/", 2)[1] if info.name.count("/") >= 1 else ""
        return None if top in MEDIA_EXCLUDE else info

    try:
        with tarfile.open(tmp, "w:gz") as tar:
            if media_root.is_dir():
                tar.add(str(media_root), arcname="media", filter=_filter)
            if remote:
                for name in _storage_files(default_storage):
                    info = tarfile.TarInfo(f"media/{name}")
                    info.size = default_storage.size(name)
                    with default_storage.open(name, "rb") as fh:
                        tar.addfile(info, fh)
        os.replace(tmp, final)
        return encrypt_if_configured(final)
    finally:
        if tmp.exists():
            tmp.unlink()


def cleanup_old_backups(backup_dir: str, keep_days: int) -> int:
    """Удалить бэкапы старше keep_days (только после успешного свежего)."""
    import time

    cutoff = time.time() - keep_days * 86400
    removed = 0
    for name in os.listdir(backup_dir):
        if not (name.startswith(("farmdb_", "media_")) and name.endswith((".dump", ".tar.gz", ".enc"))):
            continue
        path = os.path.join(backup_dir, name)
        if os.path.getmtime(path) < cutoff:
            os.remove(path)
            removed += 1
            logger.info("backup_removed", file=path)
    return removed


def notify_backup_failure(error: str) -> None:
    """Уведомить активных администраторов всех хозяйств."""
    from apps.accounts.models import User
    from apps.notifications.services import create_notification

    for admin in User.objects.filter(role="admin", is_active=True).select_related("tenant"):
        try:
            create_notification(
                user=admin,
                title=lambda: gettext("Ошибка резервного копирования"),
                message=lambda: gettext(
                    "Ночная резервная копия базы данных не создана: {error}. Проверьте место на диске "
                    "и журнал: docker compose logs celery-default.").format(error=error[:300]),
                notification_type="system",
                tenant=admin.tenant,
            )
        except Exception as exc:  # уведомление вторично, ошибку бэкапа уже залогировали
            logger.error("backup_failure_notify_failed", user=str(admin.pk), error=str(exc), exc_info=True)


# Явное имя: без него Celery зарегистрирует задачу как
# "apps.monitoring.tasks.backup.daily_backup", а CELERY_BEAT_SCHEDULE шлёт
# "apps.monitoring.tasks.daily_backup" → worker отвергает её как unregistered.
@shared_task(name="apps.monitoring.tasks.daily_backup", bind=True, max_retries=2, default_retry_delay=300)
def daily_backup(self):
    backup_dir = getattr(settings, "BACKUP_DIR", "/backups")
    keep_days = int(getattr(settings, "BACKUP_KEEP_DAYS", 7))
    os.makedirs(backup_dir, exist_ok=True)
    timestamp = timezone.localtime().strftime("%Y%m%d_%H%M%S")

    try:
        dump = dump_database(backup_dir, timestamp)
        media = archive_media(backup_dir, timestamp)
    except (BackupError, OSError) as exc:
        logger.error("backup_failed", error=str(exc), attempt=self.request.retries + 1, exc_info=True)
        if self.request.retries >= self.max_retries:
            notify_backup_failure(str(exc))
            raise
        raise self.retry(exc=exc) from exc

    removed = cleanup_old_backups(backup_dir, keep_days)
    result = {
        "file": str(dump), "size": dump.stat().st_size,
        "media": str(media) if media else None, "removed_old": removed,
    }
    logger.info("backup_completed", **result)
    return result
