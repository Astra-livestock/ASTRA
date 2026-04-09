from rest_framework.routers import DefaultRouter

from .views import OutboxEventViewSet, SyncConflictLogViewSet, SyncLogViewSet

router = DefaultRouter()
router.register("outbox", OutboxEventViewSet, basename="outbox")
router.register("sync-logs", SyncLogViewSet, basename="synclog")
router.register("sync-conflicts", SyncConflictLogViewSet, basename="syncconflict")

urlpatterns = router.urls
