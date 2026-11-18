"""DRF API для apps.finance."""
from rest_framework import serializers, viewsets
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import IsAuthenticated

from apps.accounts.authentication import BlacklistAwareJWTAuthentication
from apps.accounts.permissions import RBACPermission, TenantPermission
from apps.finance.models import (
    BatchAnimal,
    CostAllocation,
    CostCategory,
    CostCenter,
    CostEntry,
    ProductionBatch,
    RevenueEntry,
)


class _TenantScopedMixin:
    def get_queryset(self):
        return self.queryset.filter(tenant=self.request.user.tenant)

    def perform_create(self, serializer):
        extra = {"tenant": self.request.user.tenant}
        # автор записи есть только у проводок (затраты, выручка); раньше он передавался
        # и в справочники — создание центра/статьи/партии падало с 500
        if any(f.name == "recorded_by" for f in serializer.Meta.model._meta.fields):
            extra["recorded_by"] = self.request.user
        serializer.save(**extra)


class CostCenterSerializer(serializers.ModelSerializer):
    class Meta:
        model = CostCenter
        fields = ["id", "code", "name", "center_type", "parent",
                  "is_active", "created_at", "updated_at"]
        read_only_fields = ["id", "created_at", "updated_at"]


class CostCenterViewSet(_TenantScopedMixin, viewsets.ModelViewSet):
    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = CostCenterSerializer
    queryset = CostCenter.objects.all()
    read_permission = "finance:read"
    write_permission = "finance:write"


class CostCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = CostCategory
        fields = ["id", "code", "name", "category_type", "is_indirect",
                  "default_allocation_method", "is_active", "created_at"]
        read_only_fields = ["id", "created_at"]


class CostCategoryViewSet(_TenantScopedMixin, viewsets.ModelViewSet):
    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = CostCategorySerializer
    queryset = CostCategory.objects.all()
    read_permission = "finance:read"
    write_permission = "finance:write"


class ProductionBatchSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductionBatch
        fields = ["id", "code", "name", "batch_type", "status",
                  "start_date", "end_date", "head_count", "cost_center",
                  "note", "created_at", "updated_at"]
        read_only_fields = ["id", "head_count", "created_at", "updated_at"]


class ProductionBatchViewSet(_TenantScopedMixin, viewsets.ModelViewSet):
    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = ProductionBatchSerializer
    queryset = ProductionBatch.objects.all()
    read_permission = "finance:read"
    write_permission = "finance:write"


class BatchAnimalSerializer(serializers.ModelSerializer):
    class Meta:
        model = BatchAnimal
        fields = ["id", "batch", "animal", "joined_at", "left_at"]
        read_only_fields = ["id"]


class BatchAnimalViewSet(_TenantScopedMixin, viewsets.ModelViewSet):
    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = BatchAnimalSerializer
    queryset = BatchAnimal.objects.order_by("-joined_at", "id")
    read_permission = "finance:read"
    write_permission = "finance:write"


class CostEntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = CostEntry
        fields = [
            "id", "idempotency_key", "event_date", "category",
            "cost_center", "production_batch",
            "target_animal", "target_group",
            "amount", "currency", "source", "source_type", "source_id",
            "description", "document_no", "is_effective", "corrects",
            "created_at",
        ]
        read_only_fields = ["id", "is_effective", "corrects", "created_at"]


class CostEntryViewSet(_TenantScopedMixin, viewsets.ModelViewSet):
    """
    Затраты — immutable: разрешены GET/POST/HEAD/OPTIONS.
    Корректировка через @action correct, а не PATCH/DELETE.
    """

    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = CostEntrySerializer
    queryset = CostEntry.objects.select_related("category", "cost_center")
    http_method_names = ["get", "post", "head", "options"]
    read_permission = "finance:read"
    write_permission = "finance:write"


class RevenueEntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = RevenueEntry
        fields = [
            "id", "idempotency_key", "event_date", "source",
            "cost_center", "production_batch", "target_animal", "target_group",
            "amount", "currency", "quantity", "unit",
            "description", "document_no", "is_effective", "created_at",
        ]
        read_only_fields = ["id", "is_effective", "created_at"]


class RevenueEntryViewSet(_TenantScopedMixin, viewsets.ModelViewSet):
    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = RevenueEntrySerializer
    queryset = RevenueEntry.objects.all()
    http_method_names = ["get", "post", "head", "options"]
    read_permission = "finance:read"
    write_permission = "finance:write"


class CostAllocationSerializer(serializers.ModelSerializer):
    class Meta:
        model = CostAllocation
        fields = ["id", "cost_entry", "target_animal", "target_group", "target_batch",
                  "allocated_amount", "method", "note", "created_at"]
        read_only_fields = ["id", "created_at"]


class CostAllocationViewSet(_TenantScopedMixin, viewsets.ModelViewSet):
    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = CostAllocationSerializer
    # Явный порядок для стабильной пагинации (UnorderedObjectListWarning).
    queryset = CostAllocation.objects.all().order_by("id")
    read_permission = "finance:read"
    write_permission = "finance:write"
