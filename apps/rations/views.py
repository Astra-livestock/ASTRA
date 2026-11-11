"""DRF API для apps.rations."""
from rest_framework import serializers, viewsets
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import IsAuthenticated

from apps.accounts.authentication import BlacklistAwareJWTAuthentication
from apps.accounts.permissions import RBACPermission, TenantPermission
from apps.rations.models import FeedingRecord, Ration, RationAssignment, RationLine


class _TenantScopedMixin:
    def get_queryset(self):
        return self.queryset.filter(tenant=self.request.user.tenant)

    def perform_create(self, serializer):
        serializer.save(tenant=self.request.user.tenant)


class RationLineSerializer(serializers.ModelSerializer):
    class Meta:
        model = RationLine
        fields = ["id", "ration", "feed_item", "quantity_per_head_per_day",
                  "unit", "note"]
        read_only_fields = ["id"]


class RationSerializer(serializers.ModelSerializer):
    lines = RationLineSerializer(many=True, read_only=True)

    class Meta:
        model = Ration
        fields = ["id", "name", "target_species", "target_status",
                  "description", "is_active", "lines",
                  "created_at", "updated_at"]
        read_only_fields = ["id", "created_at", "updated_at"]


class RationViewSet(_TenantScopedMixin, viewsets.ModelViewSet):
    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = RationSerializer
    queryset = Ration.objects.prefetch_related("lines")
    read_permission = "ration:read"
    write_permission = "ration:write"


class RationLineViewSet(_TenantScopedMixin, viewsets.ModelViewSet):
    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = RationLineSerializer
    queryset = RationLine.objects.all()
    read_permission = "ration:read"
    write_permission = "ration:write"


class RationAssignmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = RationAssignment
        fields = ["id", "ration", "housing_group", "start_date", "end_date",
                  "head_count_override", "is_active", "note",
                  "created_at", "updated_at"]
        read_only_fields = ["id", "created_at", "updated_at"]


class RationAssignmentViewSet(_TenantScopedMixin, viewsets.ModelViewSet):
    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = RationAssignmentSerializer
    queryset = RationAssignment.objects.select_related("ration", "housing_group")
    read_permission = "ration:read"
    write_permission = "ration:write"

    def perform_create(self, serializer):
        serializer.save(
            tenant=self.request.user.tenant,
            assigned_by=self.request.user,
        )


class FeedingRecordSerializer(serializers.ModelSerializer):
    variance = serializers.DecimalField(
        max_digits=14, decimal_places=2, read_only=True,
    )

    class Meta:
        model = FeedingRecord
        fields = ["id", "ration_assignment", "housing_group", "fed_at",
                  "head_count", "expected_cost", "actual_cost", "currency",
                  "variance", "note", "created_at"]
        read_only_fields = ["id", "expected_cost", "actual_cost", "currency",
                            "variance", "created_at"]


class FeedingRecordViewSet(_TenantScopedMixin, viewsets.ReadOnlyModelViewSet):
    """
    FeedingRecord создаются через сервис feed_group(); прямой POST не предусмотрен,
    чтобы избежать рассинхрона с FeedStockMovement и CostEntry.
    """

    authentication_classes = [SessionAuthentication, BlacklistAwareJWTAuthentication]
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    serializer_class = FeedingRecordSerializer
    queryset = FeedingRecord.objects.select_related(
        "ration_assignment__ration", "housing_group", "recorded_by",
    )
    read_permission = "ration:read"
