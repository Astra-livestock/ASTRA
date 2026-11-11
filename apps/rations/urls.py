from django.urls import include, path
from rest_framework.routers import DefaultRouter

from apps.rations import views

router = DefaultRouter()
router.register("rations", views.RationViewSet, basename="rations")
router.register("ration-lines", views.RationLineViewSet, basename="ration-lines")
router.register("ration-assignments", views.RationAssignmentViewSet, basename="ration-assignments")
router.register("feeding-records", views.FeedingRecordViewSet, basename="feeding-records")

urlpatterns = [
    path("", include(router.urls)),
]
