"""
Celery-задачи для асинхронной генерации PDF (Phase 2).

Почему async:
- WeasyPrint рендерит большие отчёты (стадо 500+) 10-30 секунд.
- Синхронный flow блокирует gunicorn worker → DDoS своими силами.
- Async-task пишет результат в default storage (S3/MinIO/локальная FS),
  возвращает URL/path. Клиент опрашивает статус и качает по готовности.

Кеш-схема:
    pdf_task:{task_key} → {
        "status": "processing|ready|error",
        "url": "/media/pdfs/...",   # при ready
        "filename": "...",          # при ready
        "error": "...",             # при error
    }
TTL = 1 час.
"""
import uuid

import structlog
from celery import shared_task
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.utils.translation import gettext

logger = structlog.get_logger(__name__)


PDF_CACHE_PREFIX = "pdf_task:"
PDF_CACHE_TTL = 3600  # 1 hour
PDF_STORAGE_DIR = "pdfs/exports"


def _set_status(task_key: str, payload: dict, tenant_id: str | None = None):
    """Статус PDF-задачи (общий механизм apps/core/async_status.py, владелец — хозяйство)."""
    from apps.core import async_status

    async_status.set_status(task_key, payload, tenant_id=tenant_id)


def get_status(task_key: str) -> dict | None:
    from apps.core import async_status

    return async_status.get_status(task_key)


def _persist_pdf(pdf_bytes: bytes, filename: str, tenant_id: str) -> str:
    """
    Сохранить PDF в default_storage и вернуть URL.
    Каталог хозяйства в пути — признак владельца для apps/core/media_views.py.
    """
    relative_path = f"{PDF_STORAGE_DIR}/{tenant_id}/{uuid.uuid4().hex}_{filename}"
    saved_path = default_storage.save(relative_path, ContentFile(pdf_bytes))
    try:
        return default_storage.url(saved_path)
    except Exception:
        # Локальная FS без MEDIA_URL — отдаём относительный путь.
        return saved_path


@shared_task(name="apps.analytics.tasks.generate_animal_card_pdf_task", bind=True)
def generate_animal_card_pdf_task(self, animal_id: str, tenant_id: str, task_key: str):
    """Async-генерация PDF-карточки животного."""
    _set_status(task_key, {"status": "processing", "message": gettext("Генерация...")}, tenant_id)

    try:
        from apps.core.models import Animal

        from .pdf_export import generate_animal_card_pdf

        animal = Animal.objects.select_related(
            "species", "breed", "current_group",
        ).get(pk=animal_id, tenant_id=tenant_id)

        pdf_bytes = generate_animal_card_pdf(animal)
        filename = f"animal_{animal.inventory_number}.pdf"
        url = _persist_pdf(pdf_bytes, filename, tenant_id)

        _set_status(task_key, {
            "status": "ready",
            "url": url,
            "filename": filename,
        })
        logger.info("pdf_animal_card_ready", animal_id=animal_id, task_key=task_key)
    except Animal.DoesNotExist:
        _set_status(task_key, {"status": "error", "error": gettext("Животное не найдено.")})
    except ImportError as exc:
        logger.error("pdf_renderer_unavailable", error=str(exc), exc_info=True)
        _set_status(task_key, {"status": "error", "error": gettext("Модуль формирования PDF недоступен на сервере.")})
    except Exception as exc:
        logger.error("pdf_animal_card_failed", animal_id=animal_id, error=str(exc), exc_info=True)
        _set_status(task_key, {"status": "error", "error": gettext("Не удалось сформировать PDF. Повторите попытку позже; если ошибка повторяется — сообщите администратору (подробности в журнале).")})


@shared_task(name="apps.analytics.tasks.generate_herd_report_pdf_task", bind=True)
def generate_herd_report_pdf_task(self, tenant_id: str, species_code: str | None, task_key: str):
    """Async-генерация PDF-отчёта по стаду."""
    _set_status(task_key, {"status": "processing", "message": gettext("Сбор данных...")}, tenant_id)

    try:
        from apps.accounts.models import Tenant
        from apps.core.models import Species

        from .pdf_export import generate_herd_report_pdf

        tenant = Tenant.objects.get(pk=tenant_id)
        species = Species.objects.filter(code=species_code).first() if species_code else None
        if species_code and species is None:
            # раньше неизвестный код молча давал отчёт по всему стаду (M3)
            _set_status(task_key, {"status": "error", "error": gettext('Вид «{species_code}» не найден.').format(species_code=species_code)})
            return

        pdf_bytes = generate_herd_report_pdf(tenant, species=species)
        filename = f"herd_report{'_' + species_code if species_code else ''}.pdf"
        url = _persist_pdf(pdf_bytes, filename, tenant_id)

        _set_status(task_key, {
            "status": "ready",
            "url": url,
            "filename": filename,
        })
        logger.info("pdf_herd_report_ready", tenant_id=tenant_id, task_key=task_key)
    except ImportError as exc:
        logger.error("pdf_renderer_unavailable", error=str(exc), exc_info=True)
        _set_status(task_key, {"status": "error", "error": gettext("Модуль формирования PDF недоступен на сервере.")})
    except Exception as exc:
        logger.error("pdf_herd_report_failed", tenant_id=tenant_id, error=str(exc), exc_info=True)
        _set_status(task_key, {"status": "error", "error": gettext("Не удалось сформировать PDF. Повторите попытку позже; если ошибка повторяется — сообщите администратору (подробности в журнале).")})
