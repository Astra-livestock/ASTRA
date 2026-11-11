"""URLs apps.cv_lab (API). Подключается под /api/cv/lab/ и /api/cv/lab/."""
from django.urls import path
from rest_framework.routers import DefaultRouter

from . import views
from .views_sse import LabLiveStreamView

router = DefaultRouter()
router.register(r"cv/lab/lab-sessions", views.LabSessionViewSet, basename="lab-session")
router.register(r"cv/lab/datasets", views.LabDatasetViewSet, basename="lab-dataset")
router.register(r"cv/lab/dataset-items", views.LabDatasetItemViewSet, basename="lab-dataset-item")
router.register(r"cv/lab/annotations", views.LabAnnotationViewSet, basename="lab-annotation")
router.register(r"cv/lab/counting-gt", views.LabCountingGTViewSet, basename="lab-counting-gt")
router.register(r"cv/lab/runs", views.LabRunViewSet, basename="lab-run")
router.register(r"cv/lab/metrics", views.LabMetricSnapshotViewSet, basename="lab-metric")
router.register(r"cv/lab/live-sessions", views.LabLiveSessionViewSet, basename="lab-live-session")
router.register(r"cv/lab/training-jobs", views.LabTrainingJobViewSet, basename="lab-training-job")

urlpatterns: list = [
    path("cv/lab/system/snapshot/", views.SystemSnapshotView.as_view(), name="lab-system-snapshot"),
    # SSE-стрим для live-сессии (DRF router не умеет streaming responses красиво).
    path("cv/lab/live-sessions/<uuid:pk>/stream/", LabLiveStreamView.as_view(), name="lab-live-stream"),
]

urlpatterns += router.urls
