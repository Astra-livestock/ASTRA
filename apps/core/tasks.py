"""
Celery-задачи приложения core (FIX P1-5).
- import_animals_task: асинхронный импорт животных из Excel.
"""

import io
from datetime import datetime

import structlog
from celery import shared_task
from django.core.cache import cache
from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction

logger = structlog.get_logger(__name__)

IMPORT_CACHE_TTL = 3600  # 1 час


@shared_task(name="apps.core.tasks.import_animals_task", bind=True)
def import_animals_task(self, file_path: str, user_id: str, tenant_id: str, task_key: str):
    """
    Асинхронный импорт животных из Excel (openpyxl).
    Прогресс и результат сохраняются в Redis-кэш по task_key.
    По завершении создаёт уведомление пользователю.
    """
    from apps.accounts.models import User
    from apps.core.models import Animal, Breed, Species
    from apps.notifications.services import create_notification

    try:
        import openpyxl
    except ImportError:
        _save_result(task_key, "danger", "openpyxl не установлен.", [])
        return

    try:
        user = User.objects.get(pk=user_id)
        tenant = user.tenant
    except User.DoesNotExist:
        _save_result(task_key, "danger", "Пользователь не найден.", [])
        return

    if not tenant:
        _save_result(task_key, "danger", "Нет привязки к хозяйству.", [])
        return

    # Обновляем статус: processing
    cache.set(task_key, {"status": "processing", "message": "Загрузка файла..."}, IMPORT_CACHE_TTL)

    try:
        # file_path — путь в default_storage (общий для web и worker).
        with default_storage.open(file_path, "rb") as fh:
            wb = openpyxl.load_workbook(io.BytesIO(fh.read()), read_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(min_row=2, values_only=True))
        wb.close()
    except Exception as e:
        _save_result(task_key, "danger", f"Не удалось открыть файл: {e}", [])
        _delete_upload(file_path)
        return

    if not rows:
        _save_result(task_key, "warning", "Файл пуст.", [])
        _delete_upload(file_path)
        return

    total = len(rows)
    cache.set(task_key, {"status": "processing", "message": f"Обработка {total} строк...", "total": total, "processed": 0}, IMPORT_CACHE_TTL)

    species_map = {s.code: s for s in Species.objects.all()}
    breed_cache = {}

    created = 0
    errors = []

    for i, row in enumerate(rows, start=2):
        if len(row) < 6:
            errors.append({"row": i, "error": "Недостаточно колонок"})
            continue

        inv_num, name, species_code, breed_name, sex, dob = row[:6]
        rfid_tag = row[6] if len(row) > 6 else ""

        if not inv_num or not species_code or not sex or not dob:
            errors.append({"row": i, "error": "Пустые обязательные поля"})
            continue

        species = species_map.get(str(species_code).strip())
        if not species:
            errors.append({"row": i, "error": f"Вид «{species_code}» не найден"})
            continue

        if sex not in ("male", "female"):
            errors.append({"row": i, "error": f"Пол «{sex}» — ожидается male/female"})
            continue

        breed_key = (species.id, str(breed_name).strip())
        if breed_key not in breed_cache:
            breed, _ = Breed.objects.get_or_create(
                species=species, name=str(breed_name).strip(),
            )
            breed_cache[breed_key] = breed
        breed = breed_cache[breed_key]

        if isinstance(dob, datetime):
            dob = dob.date()
        elif isinstance(dob, str):
            try:
                dob = datetime.strptime(dob.strip(), "%Y-%m-%d").date()
            except ValueError:
                errors.append({"row": i, "error": f"Дата «{dob}» — ожидается YYYY-MM-DD"})
                continue

        inv_num = str(inv_num).strip()

        if Animal.objects.filter(tenant=tenant, inventory_number=inv_num).exists():
            errors.append({"row": i, "error": f"Номер «{inv_num}» уже существует"})
            continue

        # Savepoint на строку: дубликат RFID / некорректная дата не должны
        # обрушить весь импорт (иначе статус навсегда застревает в "processing").
        try:
            with transaction.atomic():
                Animal.objects.create(
                    inventory_number=inv_num,
                    name=str(name or "").strip(),
                    species=species,
                    breed=breed,
                    sex=sex,
                    date_of_birth=dob,
                    rfid_tag=str(rfid_tag or "").strip(),
                    tenant=tenant,
                )
        except IntegrityError:
            errors.append({"row": i, "error": f"Дубликат номера или RFID «{rfid_tag}»"})
            continue
        except Exception as exc:  # noqa: BLE001 — ошибка конкретной строки
            errors.append({"row": i, "error": f"Некорректные данные: {exc}"})
            continue
        created += 1

        # Обновляем прогресс каждые 50 строк
        if (i - 1) % 50 == 0:
            cache.set(task_key, {
                "status": "processing",
                "message": f"Обработано {i - 1} из {total}...",
                "total": total,
                "processed": i - 1,
            }, IMPORT_CACHE_TTL)

    # Сохраняем результат
    status = "success" if not errors else ("warning" if created else "danger")
    message = f"Импортировано: {created}. Ошибок: {len(errors)}."
    _save_result(task_key, status, message, errors[:20])

    # Уведомление
    create_notification(
        user=user,
        title="Импорт завершён",
        message=message,
        notification_type="import_complete",
        tenant=tenant,
    )

    _delete_upload(file_path)

    logger.info("import_completed", created=created, errors=len(errors), user=str(user))


def _save_result(task_key: str, status: str, message: str, errors: list):
    """Сохранить результат импорта в кэш."""
    cache.set(task_key, {
        "status": status,
        "message": message,
        "errors": errors,
        "done": True,
    }, IMPORT_CACHE_TTL)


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
