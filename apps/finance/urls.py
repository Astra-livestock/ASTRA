from django.urls import include, path
from rest_framework.routers import DefaultRouter

from apps.finance import views

router = DefaultRouter()
router.register("cost-centers", views.CostCenterViewSet, basename="cost-centers")
router.register("cost-categories", views.CostCategoryViewSet, basename="cost-categories")
router.register("production-batches", views.ProductionBatchViewSet, basename="production-batches")
router.register("batch-animals", views.BatchAnimalViewSet, basename="batch-animals")
router.register("cost-entries", views.CostEntryViewSet, basename="cost-entries")
router.register("revenue-entries", views.RevenueEntryViewSet, basename="revenue-entries")
router.register("cost-allocations", views.CostAllocationViewSet, basename="cost-allocations")

urlpatterns = [
    path("", include(router.urls)),
]
