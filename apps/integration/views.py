from rest_framework import mixins, viewsets
from rest_framework.permissions import IsAuthenticated

from apps.accounts.permissions import RBACPermission, TenantPermission

from .models import OutboxEvent, SyncConflictLog, SyncLog
from .serializers import OutboxEventSerializer, SyncConflictLogSerializer, SyncLogSerializer


class OutboxEventViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """
    Просмотр Outbox-событий.
    RBAC: admin, support (TABLE 14, строка OutboxEvent / SyncLog).
    """

    serializer_class = OutboxEventSerializer
    queryset = OutboxEvent.objects.none()  # модель для OpenAPI; данные — get_queryset()
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "outbox:read"
    write_permission = "sync:write"

    def get_queryset(self):
        if not self.request.user.tenant_id:
            return OutboxEvent.objects.none()
        qs = OutboxEvent.objects.filter(tenant=self.request.user.tenant)

        status = self.request.query_params.get("status")
        if status:
            qs = qs.filter(status=status)

        return qs


class SyncLogViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Логи синхронизации — readonly для admin/support."""

    serializer_class = SyncLogSerializer
    queryset = SyncLog.objects.none()  # модель для OpenAPI; данные — get_queryset()
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "sync:read"
    write_permission = "sync:write"

    def get_queryset(self):
        if not self.request.user.tenant_id:
            return SyncLog.objects.none()
        return SyncLog.objects.filter(tenant=self.request.user.tenant)


class SyncConflictLogViewSet(viewsets.ModelViewSet):
    """
    Конфликты синхронизации — admin может разрешать.
    Support: только просмотр.
    """

    serializer_class = SyncConflictLogSerializer
    queryset = SyncConflictLog.objects.none()  # модель для OpenAPI; данные — get_queryset()
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "sync:read"
    write_permission = "sync:write"

    def get_queryset(self):
        if not self.request.user.tenant_id:
            return SyncConflictLog.objects.none()
        qs = SyncConflictLog.objects.filter(tenant=self.request.user.tenant)

        pending = self.request.query_params.get("pending")
        if pending == "true":
            qs = qs.filter(resolved_at__isnull=True)

        return qs
