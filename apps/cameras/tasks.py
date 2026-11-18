"""
Celery-задачи apps.cameras.

Очередь `cv` (см. CELERY_TASK_ROUTES в config.settings.base).
"""
from __future__ import annotations

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(name="apps.cameras.tasks.reconstruct_point_cloud_async", bind=True, max_retries=2)
def reconstruct_point_cloud_async(
    self,
    raw_cloud_id: str,
    voxel_size_m: float = 0.01,
    statistical_nb: int = 20,
    statistical_std_ratio: float = 2.0,
):
    """Асинхронная реконструкция облака точек (фильтр + downsample)."""
    from . import services
    from .models import PointCloud

    try:
        raw = PointCloud.objects.get(pk=raw_cloud_id)
    except PointCloud.DoesNotExist:
        logger.warning("PointCloud %s не найдено — задача пропущена", raw_cloud_id)
        return None
    rec = services.reconstruct_point_cloud(
        raw_cloud=raw,
        voxel_size_m=voxel_size_m,
        statistical_nb=statistical_nb,
        statistical_std_ratio=statistical_std_ratio,
    )
    return str(rec.id)


@shared_task(name="apps.cameras.tasks.reconcile_recordings")
def reconcile_recordings() -> int:
    """Завершить записи, чей процесс-владелец остановлен (каждые 5 минут)."""
    from .recording_services import reconcile_orphan_recordings

    return reconcile_orphan_recordings()
