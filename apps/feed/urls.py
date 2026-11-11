from django.urls import include, path
from rest_framework.routers import DefaultRouter

from apps.feed import views

router = DefaultRouter()
router.register("feed-items", views.FeedItemViewSet, basename="feed-items")
router.register("feed-suppliers", views.FeedSupplierViewSet, basename="feed-suppliers")
router.register("feed-warehouses", views.FeedWarehouseViewSet, basename="feed-warehouses")
router.register("feed-batches", views.FeedBatchViewSet, basename="feed-batches")
router.register("feed-movements", views.FeedStockMovementViewSet, basename="feed-movements")
router.register("feed-balances", views.FeedStockBalanceViewSet, basename="feed-balances")

urlpatterns = [
    path("", include(router.urls)),
]
