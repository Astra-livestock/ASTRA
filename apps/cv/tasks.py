"""
Celery-задачи apps.cv (очередь `cv`).
"""
from __future__ import annotations

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(name="apps.cv.tasks.run_counting_async", bind=True, max_retries=2)
def run_counting_async(self, counting_session_id: str, model_version_id: str | None = None):
    from . import services
    from .models import CountingSession, ModelVersion

    try:
        session = CountingSession.objects.get(pk=counting_session_id)
    except CountingSession.DoesNotExist:
        logger.warning("CountingSession %s не найдена", counting_session_id)
        return None
    mv = None
    if model_version_id:
        mv = ModelVersion.objects.filter(pk=model_version_id).first()
    services.run_counting_on_session(counting_session=session, model_version=mv)
    return str(session.id)


@shared_task(name="apps.cv.tasks.score_health_async", bind=True, max_retries=2)
def score_health_async(
    self,
    tenant_id: str,
    species_id: str,
    capture_id: str,
    animal_id: str | None = None,
    model_version_id: str | None = None,
):
    from apps.accounts.models import Tenant
    from apps.cameras.models import Capture
    from apps.core.models import Animal, Species

    from . import services
    from .models import ModelVersion

    tenant = Tenant.objects.get(pk=tenant_id)
    species = Species.objects.get(pk=species_id)
    capture = Capture.objects.get(pk=capture_id)
    animal = Animal.objects.filter(pk=animal_id, tenant=tenant).first() if animal_id else None
    mv = ModelVersion.objects.filter(pk=model_version_id).first() if model_version_id else None
    assessment = services.score_health_from_capture(
        tenant=tenant,
        species=species,
        capture=capture,
        animal=animal,
        model_version=mv,
    )
    return str(assessment.id)


@shared_task(
    name="apps.cv.tasks.process_uploaded_video",
    bind=True,
    max_retries=1,
    soft_time_limit=60 * 60,  # 1 час soft / 1.5 часа hard
    time_limit=60 * 90,
)
def process_uploaded_video_task(
    self,
    uploaded_video_id: str,
    render_overlay: bool = False,
):
    """
    Background-обработка одного UploadedVideo.

    Запускается из VideoUploadViewSet.start. ID Celery-таска записывается
    в UploadedVideo.celery_task_id, чтобы UI мог проверить статус.
    """
    from . import services
    from .models import UploadedVideo

    try:
        UploadedVideo.objects.filter(pk=uploaded_video_id).update(celery_task_id=self.request.id or "")
    except Exception:
        logger.warning("не удалось записать celery_task_id для %s", uploaded_video_id)

    uv = services.process_uploaded_video(
        uploaded_video_id=uploaded_video_id,
        render_overlay=render_overlay,
    )
    return {"id": str(uv.id), "status": uv.status, "result": uv.result_json}
