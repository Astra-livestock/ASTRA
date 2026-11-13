"""
Celery-задачи приложения core (FIX P1-5).
- import_animals_task: асинхронный импорт животных из Excel.
"""

import structlog
from celery import shared_task
from django.core.files.storage import default_storage
from django.utils.translation import gettext

logger = structlog.get_logger(__name__)

IMPORT_CACHE_TTL = 3600  # 1 час


@shared_task(name="apps.core.tasks.import_animals_task", bind=True, soft_time_limit=1500, time_limit=1800)
def import_animals_task(self, file_path: str, user_id: str, tenant_id: str, task_key: str, fmt: str = "excel"):
    """
    Импорт животных из Excel (fmt="excel") или СЕЛЭКС (fmt="seleks").

    Прогресс и результат — в кэше по task_key (опрос со страницы импорта).
    Любой исход, включая непредвиденную ошибку, завершается финальным
    статусом и удалением загруженного файла (раньше статус мог навсегда
    остаться «processing» — .full-review Q-H5).
    """
    from apps.accounts.models import User
    from apps.notifications.services import create_notification

    from .importers import ImportFormatError, import_rows, parse_excel, parse_seleks

    user = None
    try:
        user = User.objects.select_related("tenant").get(pk=user_id)
        tenant = user.tenant
        if not tenant or str(tenant.pk) != str(tenant_id):
            _save_result(task_key, "danger", gettext("Нет привязки к хозяйству."), [], user_id)
            return

        _progress(task_key, user_id, gettext("Чтение файла..."))
        with default_storage.open(file_path, "rb") as fh:
            raw = fh.read()
        rows = (parse_seleks if fmt == "seleks" else parse_excel)(raw)
        if not rows:
            _save_result(task_key, "warning", gettext("Файл пуст: нет строк с данными."), [], user_id)
            return

        total = len(rows)
        _progress(task_key, user_id, gettext('Обработка {total} строк...').format(total=total), total=total, processed=0)
        created, errors = import_rows(
            rows, tenant,
            progress=lambda n, t: _progress(task_key, user_id, gettext('Обработано {n} из {t}...').format(n=n, t=t), total=t, processed=n),
        )
        status = "success" if not errors else ("warning" if created else "danger")
        message = gettext('Импортировано: {created}. Ошибок: {len}.').format(created=created, len=len(errors))
        if len(errors) > 50:
            message += gettext(' Показаны первые 50 ошибок из {len}.').format(len=len(errors))  # M11
        _save_result(task_key, status, message, errors[:50], user_id)
        create_notification(
            user=user, title=gettext("Импорт завершён"), message=message,
            notification_type="import_complete", tenant=tenant,
        )
        logger.info("import_completed", fmt=fmt, created=created, errors=len(errors), user=str(user))
    except ImportFormatError as exc:
        _save_result(task_key, "danger", str(exc), [], user_id)
    except User.DoesNotExist:
        _save_result(task_key, "danger", gettext("Пользователь не найден."), [], user_id)
    except Exception as exc:
        logger.error("import_failed", fmt=fmt, task_key=task_key, error=str(exc), exc_info=True)
        _save_result(task_key, "danger", gettext('Импорт прерван из-за внутренней ошибки: {type}. Попробуйте ещё раз или обратитесь к администратору.').format(type=type(exc).__name__), [], user_id)
    finally:
        _delete_upload(file_path)


def _progress(task_key: str, user_id: str, message: str, **extra):
    from . import async_status

    async_status.set_status(task_key, {"status": "processing", "message": message, **extra}, user_id=user_id)


def _save_result(task_key: str, status: str, message: str, errors: list, user_id: str = ""):
    """Итог импорта (общий механизм apps/core/async_status.py, владелец — пользователь)."""
    from . import async_status

    async_status.set_status(task_key, {"status": status, "message": message, "errors": errors, "done": True},
                            user_id=user_id or None)


def _delete_upload(file_path: str):
    """Удалить загруженный файл импорта из storage (ошибки игнорируем)."""
    try:
        default_storage.delete(file_path)
    except Exception:  # noqa: BLE001
        logger.warning("import_upload_delete_failed", file_path=file_path)


@shared_task(name="apps.core.tasks.cleanup_temporary_media")
def cleanup_temporary_media(max_age_hours: int = 24):
    """
    Удалить временные файлы старше max_age_hours: PDF-экспорты (ссылка на них
    живёт в кэше статуса задачи 1 час) и необработанные загрузки импорта.
    Без этого media росла бесконечно (.full-review P2: «PDF не удаляются»).
    """
    from datetime import timedelta

    from django.utils import timezone

    cutoff = timezone.now() - timedelta(hours=max_age_hours)
    removed = 0

    def _walk(prefix):
        nonlocal removed
        try:
            dirs, files = default_storage.listdir(prefix)
        except FileNotFoundError:
            return
        for name in files:
            path = f"{prefix}/{name}"
            try:
                modified = default_storage.get_modified_time(path)
            except (OSError, NotImplementedError):
                continue
            if modified < cutoff:
                default_storage.delete(path)
                removed += 1
        for sub in dirs:
            _walk(f"{prefix}/{sub}")

    for root in ("pdfs/exports", "imports"):
        _walk(root)
    logger.info("cleanup_temporary_media_done", removed=removed)
    return removed
