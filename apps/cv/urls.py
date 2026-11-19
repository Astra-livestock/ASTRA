"""URLs apps.cv (API)."""
from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register(r"models", views.ModelVersionViewSet, basename="model-version")
router.register(r"inference-runs", views.InferenceRunViewSet, basename="inference-run")
router.register(r"counting-sessions", views.CountingSessionViewSet, basename="counting-session")
router.register(r"headcount-reconciliations", views.HeadcountReconciliationViewSet,
                basename="headcount-reconciliation")
router.register(r"health-assessments", views.HealthAssessmentViewSet, basename="health-assessment")
router.register(r"uploaded-videos", views.UploadedVideoViewSet, basename="uploaded-video")
router.register(r"difficult-frames", views.DifficultFrameViewSet, basename="difficult-frame")

urlpatterns = router.urls
