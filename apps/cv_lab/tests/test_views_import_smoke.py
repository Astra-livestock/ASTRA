"""
Защита от регрессии Bug #5 (LabLiveSession ImportError в production):

Если apps/cv_lab/models.py будет рефакториться и LabLiveSession переедет
или удалится — этот тест поймает поломку при сборке URL'ов раньше, чем
prod-страница `/cv/lab/` начнёт отдавать 503.
"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.smoke


def test_cv_lab_views_imports():
    """import apps.cv_lab.views — без ImportError'ов."""
    from apps.cv_lab import views  # noqa: F401


def test_cv_lab_models_imports():
    from apps.cv_lab import models  # noqa: F401

    # Все ключевые классы доступны:
    from apps.cv_lab.models import (  # noqa: F401
        LabAnnotation,
        LabAuditLog,
        LabCountingGT,
        LabDataset,
        LabDatasetItem,
        LabLiveSession,
        LabLiveTick,
        LabMetricSnapshot,
        LabPrediction,
        LabRun,
        LabSession,
        LabTrainingJob,
        LabTrainingMetric,
    )


def test_cv_lab_urls_resolve():
    """URLconf грузится — поймает ошибку маршрутизации до production."""
    # Любой именованный URL — главное что URL-граф собирается
    from apps.cv_lab import urls  # noqa: F401
