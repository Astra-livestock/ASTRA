"""
DRF API для apps.feed: items / suppliers / warehouses / batches / movements.
Балансы/прогноз — только чтение через action.
"""

from rest_framework import serializers, viewsets
from rest_framework.authentication import SessionAuthentication
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.accounts.authentication import BlacklistAwareJWTAuthentication
from apps.accounts.permissions import RBACPermission, TenantPermission
from apps.core.mixins import TenantFilteredSerializerMixin
from apps.feed.models import (
    FeedBatch,
    FeedItem,
    FeedStockBalance,
    FeedStockMovement,
    FeedSupplier,
    FeedWarehouse,
)
from apps.feed.services import (
    FeedStockService,
    feed_horizon_summary,
)


class _TenantScopedMixin:
    def get_queryset(self):
        return self.queryset.filter(tenant=self.request.user.tenant)

    def perform_create(self, serializer):
        serializer.save(tenant=self.request.user.tenant)


class FeedItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = FeedItem
        fields = [
            "id", "sku", "name", "feed_type", "unit",
            "description", "nutrient_data", "is_active",
            "created_at", "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]


class FeedItemViewSet(_TenantScopedMixin, viewsets.ModelViewSet):
    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = FeedItemSerializer
    queryset = FeedItem.objects.all()
    read_permission = "feed:read"
    write_permission = "feed:write"


class FeedSupplierSerializer(serializers.ModelSerializer):
    class Meta:
        model = FeedSupplier
        fields = ["id", "name", "contact", "inn", "note", "is_active", "created_at"]
        read_only_fields = ["id", "created_at"]


class FeedSupplierViewSet(_TenantScopedMixin, viewsets.ModelViewSet):
    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = FeedSupplierSerializer
    queryset = FeedSupplier.objects.all()
    read_permission = "feed:read"
    write_permission = "feed:write"


class FeedWarehouseSerializer(serializers.ModelSerializer):
    class Meta:
        model = FeedWarehouse
        fields = ["id", "name", "location", "is_active", "created_at"]
        read_only_fields = ["id", "created_at"]


class FeedWarehouseViewSet(_TenantScopedMixin, viewsets.ModelViewSet):
    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = FeedWarehouseSerializer
    queryset = FeedWarehouse.objects.all()
    read_permission = "feed:read"
    write_permission = "feed:write"


class FeedBatchSerializer(TenantFilteredSerializerMixin, serializers.ModelSerializer):
    # FK feed_item/supplier фильтруются по tenant → запрет cross-tenant FK injection.
    tenant_filtered_fields = {"feed_item": FeedItem, "supplier": FeedSupplier}

    class Meta:
        model = FeedBatch
        fields = [
            "id", "feed_item", "supplier", "batch_number",
            "manufactured_at", "expires_at",
            "initial_quantity", "unit_cost", "currency",
            "quality_certificate", "is_quarantined", "note",
            "created_at", "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]


class FeedBatchViewSet(_TenantScopedMixin, viewsets.ModelViewSet):
    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = FeedBatchSerializer
    queryset = FeedBatch.objects.select_related("feed_item", "supplier")
    read_permission = "feed:read"
    write_permission = "feed:write"


class FeedStockMovementSerializer(TenantFilteredSerializerMixin, serializers.ModelSerializer):
    # Все FK (партия/склады/группа/животное) ограничены tenant'ом пользователя.
    tenant_filtered_fields = {
        "batch": FeedBatch,
        "warehouse": FeedWarehouse,
        "destination_warehouse": FeedWarehouse,
        "consumed_by_group": "core.HousingGroup",
        "consumed_by_animal": "core.Animal",
    }

    class Meta:
        model = FeedStockMovement
        fields = [
            "id", "idempotency_key", "movement_type",
            "batch", "warehouse", "destination_warehouse",
            "correlation_uuid",
            "quantity", "unit", "unit_cost", "total_cost", "currency",
            "movement_date", "document_no",
            "consumed_by_group", "consumed_by_animal",
            "note", "created_at",
        ]
        read_only_fields = ["id", "correlation_uuid", "created_at"]


class FeedStockMovementViewSet(_TenantScopedMixin, viewsets.ModelViewSet):
    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = FeedStockMovementSerializer
    queryset = FeedStockMovement.objects.select_related("batch__feed_item", "warehouse")
    http_method_names = ["get", "post", "head", "options"]
    read_permission = "feed:read"
    write_permission = "feed:write"

    def perform_create(self, serializer):
        movement = serializer.save(
            tenant=self.request.user.tenant,
            recorded_by=self.request.user,
        )
        # Применяем к балансу. ValidationError из service → 400 в DRF.
        FeedStockService.apply_movement(movement)


class FeedStockBalanceSerializer(serializers.ModelSerializer):
    feed_item_name = serializers.CharField(source="batch.feed_item.name", read_only=True)
    warehouse_name = serializers.CharField(source="warehouse.name", read_only=True)

    class Meta:
        model = FeedStockBalance
        fields = ["id", "batch", "warehouse", "quantity", "last_movement_at",
                  "feed_item_name", "warehouse_name"]


class FeedStockBalanceViewSet(_TenantScopedMixin, viewsets.ReadOnlyModelViewSet):
    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = FeedStockBalanceSerializer
    # Явный порядок — иначе пагинация даёт UnorderedObjectListWarning и нестабильные страницы.
    queryset = FeedStockBalance.objects.select_related("batch__feed_item", "warehouse").order_by("-last_movement_at", "id")
    read_permission = "feed:read"

    @action(detail=False, methods=["get"])
    def horizon(self, request):
        """GET /api/feed-balances/horizon/?window=30 — прогноз дней по item."""
        tenant = request.user.tenant
        if not tenant:
            return Response({"items": []})
        try:
            window = int(request.query_params.get("window", 30))
        except (TypeError, ValueError):
            window = 30
        return Response({
            "items": feed_horizon_summary(tenant=tenant, window_days=window),
            "window_days": window,
        })
