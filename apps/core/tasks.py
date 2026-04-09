"""
Celery-задачи приложения core (FIX P1-5).
- import_animals_task: асинхронный импорт животных из Excel.
"""

from datetime import date as dt_date, datetime

import structlog
from celery import shared_task
from django.core.cache import cache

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
        wb = openpyxl.load_workbook(file_path, read_only=True)
        ws = wb.active
    except Exception as e:
        _save_result(task_key, "danger", f"Не удалось открыть файл: {e}", [])
        return

    rows = list(ws.iter_rows(min_row=2, values_only=True))
    if not rows:
        _save_result(task_key, "warning", "Файл пуст.", [])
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

    # Удаляем временный файл
    import os
    try:
        os.remove(file_path)
    except OSError:
        pass

    logger.info("import_completed", created=created, errors=len(errors), user=str(user))


def _save_result(task_key: str, status: str, message: str, errors: list):
    """Сохранить результат импорта в кэш."""
    cache.set(task_key, {
        "status": status,
        "message": message,
        "errors": errors,
        "done": True,
    }, IMPORT_CACHE_TTL)
