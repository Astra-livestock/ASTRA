"""Импорт Excel и СЕЛЭКС (фоновые задачи)."""
import uuid

import structlog
from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import render
from django.utils.translation import gettext

from apps.accounts.decorators import permission_required

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Import Excel
# ---------------------------------------------------------------------------

@permission_required("import:excel")
def import_animals(request):
    """Загрузка Excel → Celery-задача → опрос статуса на странице."""
    task_key = None
    if request.method == "POST" and request.FILES.get("file"):
        task_key = _start_import(request, "excel", (".xlsx", ".xlsm"), gettext("Поддерживаются только файлы Excel (.xlsx)."))
    return render(request, "core/import.html", {"result": None, "task_key": task_key})


MAX_IMPORT_UPLOAD_MB = 20


def _start_import(request, fmt, suffixes, wrong_type_message):
    """Сохранить загрузку в общее хранилище и поставить задачу импорта."""
    import os

    from django.core.files.storage import default_storage

    uploaded = request.FILES["file"]
    suffix = os.path.splitext(uploaded.name)[1].lower()
    if suffix not in suffixes:
        messages.error(request, wrong_type_message)
        return None
    if uploaded.size > MAX_IMPORT_UPLOAD_MB * 1024 * 1024:
        messages.error(request, gettext('Файл больше {MAX_IMPORT_UPLOAD_MB} МБ.').format(MAX_IMPORT_UPLOAD_MB=MAX_IMPORT_UPLOAD_MB))
        return None

    # default_storage (общий том media), а не /tmp: web и Celery worker в
    # Docker — разные контейнеры, локальный /tmp web воркеру не виден.
    storage_path = default_storage.save(f"imports/import_{uuid.uuid4().hex}{suffix}", uploaded)
    task_key = f"import_{uuid.uuid4().hex}"
    from .. import async_status

    async_status.set_status(task_key, {"status": "processing", "message": gettext("Задача поставлена в очередь...")},
                            user_id=request.user.id)

    from ..tasks import import_animals_task
    try:
        import_animals_task.delay(
            file_path=storage_path, user_id=str(request.user.id),
            tenant_id=str(request.user.tenant_id), task_key=task_key, fmt=fmt,
        )
    except Exception as exc:  # брокер недоступен: без 500 и «осиротевших» файлов (M8)
        logger.error("import_enqueue_failed", task_key=task_key, error=str(exc), exc_info=True)
        default_storage.delete(storage_path)
        async_status.delete(task_key)
        messages.error(request, gettext("Фоновая обработка временно недоступна. Повторите загрузку позже."))
        return None
    return task_key


@permission_required("import:excel")
def import_status(request, task_key):
    """AJAX-эндпоинт для проверки статуса импорта."""
    from .. import async_status

    # Статус импорта виден только запустившему его пользователю
    data = async_status.get_status_for(task_key, request.user)
    if data is None:
        return JsonResponse({"status": "unknown", "message": gettext("Задача не найдена.")})
    return JsonResponse(data)


@permission_required("import:excel")
def import_seleks(request):
    """Импорт из формата СЕЛЭКС (CSV, ';', Windows-1251 или UTF-8) — через Celery."""
    task_key = None
    if request.method == "POST" and request.FILES.get("file"):
        task_key = _start_import(request, "seleks", (".csv", ".txt"), gettext("Ожидается файл СЕЛЭКС (.csv)."))
    return render(request, "core/import_seleks.html", {"task_key": task_key})
