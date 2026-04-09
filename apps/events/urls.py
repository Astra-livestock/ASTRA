from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register("weighings", views.WeighingRecordViewSet, basename="weighings")
router.register("transfers", views.TransferRecordViewSet, basename="transfers")
router.register("cullings", views.CullingDecisionViewSet, basename="cullings")

urlpatterns = [
    path("", include(router.urls)),
]
