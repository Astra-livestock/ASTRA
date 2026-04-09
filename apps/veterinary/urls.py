from rest_framework.routers import DefaultRouter

from .views import VetDrugViewSet, VeterinaryActionViewSet, VetScheduleViewSet

router = DefaultRouter()
router.register("vet-actions", VeterinaryActionViewSet, basename="vetaction")
router.register("vet-drugs", VetDrugViewSet, basename="vetdrug")
router.register("vet-schedules", VetScheduleViewSet, basename="vetschedule")

urlpatterns = router.urls
