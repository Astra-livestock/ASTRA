from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.accounts.permissions import IsAdmin, TenantPermission

from .models import Notification, NotificationRule
from .serializers import NotificationSerializer, NotificationRuleSerializer


class NotificationViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """
    Уведомления текущего пользователя.
    PATCH — пометить как прочитанное.
    """

    serializer_class = NotificationSerializer
    permission_classes = [IsAuthenticated, TenantPermission]

    def get_queryset(self):
        return Notification.objects.filter(user=self.request.user)

    @action(detail=False, methods=["post"])
    def mark_all_read(self, request):
        """Пометить все уведомления как прочитанные."""
        count = Notification.objects.filter(
            user=request.user, is_read=False,
        ).update(is_read=True)
        return Response({"marked": count})

    @action(detail=False, methods=["get"])
    def unread_count(self, request):
        """Количество непрочитанных уведомлений."""
        count = Notification.objects.filter(
            user=request.user, is_read=False,
        ).count()
        return Response({"count": count})


class NotificationRuleViewSet(viewsets.ModelViewSet):
    """Правила уведомлений — только admin."""

    serializer_class = NotificationRuleSerializer
    permission_classes = [IsAuthenticated, TenantPermission, IsAdmin]

    def get_queryset(self):
        if not self.request.user.tenant_id:
            return NotificationRule.objects.none()
        return NotificationRule.objects.filter(tenant=self.request.user.tenant)

    def perform_create(self, serializer):
        serializer.save(tenant=self.request.user.tenant)
