from django.utils.translation import gettext
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.accounts.permissions import RBACPermission, TenantPermission

from .models import Notification, NotificationRule
from .serializers import NotificationRuleSerializer, NotificationSerializer


class NotificationViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """
    Уведомления текущего пользователя.
    PATCH — пометить как прочитанное (требует notification:write).
    """

    serializer_class = NotificationSerializer
    queryset = Notification.objects.none()  # модель для OpenAPI; данные — get_queryset()
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "notification:read"
    write_permission = "notification:write"

    def get_queryset(self):
        # Двойная фильтрация: tenant + пользователь.
        # Tenant нужен на случай, если у пользователя сменился tenant
        # (suspicion: utkonos), а уведомления из старого остались.
        if not self.request.user.tenant_id:
            return Notification.objects.none()
        return Notification.objects.filter(
            user=self.request.user,
            tenant=self.request.user.tenant,
        )

    def partial_update(self, request, *args, **kwargs):
        """PATCH: разрешаем менять только is_read (whitelist)."""
        instance = self.get_object()
        if "is_read" in request.data:
            instance.is_read = bool(request.data["is_read"])
            instance.save(update_fields=["is_read"])
        serializer = self.get_serializer(instance)
        return Response(serializer.data)

    def update(self, request, *args, **kwargs):
        # PUT не разрешён — только PATCH с whitelist-полями.
        from rest_framework import status
        return Response(
            {"detail": gettext("Используйте PATCH с полем is_read.")},
            status=status.HTTP_405_METHOD_NOT_ALLOWED,
        )

    @action(detail=False, methods=["post"])
    def mark_all_read(self, request):
        """Пометить все уведомления как прочитанные."""
        count = self.get_queryset().filter(is_read=False).update(is_read=True)
        return Response({"marked": count})

    @action(detail=False, methods=["get"])
    def unread_count(self, request):
        """Количество непрочитанных уведомлений."""
        count = self.get_queryset().filter(is_read=False).count()
        return Response({"count": count})


class NotificationRuleViewSet(viewsets.ModelViewSet):
    """Правила уведомлений — только admin (notification_rule:write)."""

    serializer_class = NotificationRuleSerializer
    queryset = NotificationRule.objects.none()  # модель для OpenAPI; данные — get_queryset()
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "notification_rule:read"
    write_permission = "notification_rule:write"

    def get_queryset(self):
        if not self.request.user.tenant_id:
            return NotificationRule.objects.none()
        return NotificationRule.objects.filter(tenant=self.request.user.tenant)

    def perform_create(self, serializer):
        serializer.save(tenant=self.request.user.tenant)
