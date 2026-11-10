from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated

from apps.accounts.permissions import RBACPermission, TenantPermission
from apps.core.viewsets import ImmutableEventViewSet

from .models import VetDrug, VeterinaryAction, VetSchedule
from .serializers import VetDrugSerializer, VeterinaryActionSerializer, VetScheduleSerializer


class VeterinaryActionViewSet(ImmutableEventViewSet):
    """
    Immutable ViewSet для ветеринарных действий.
    RBAC: создание/коррекция — admin, vet (TABLE 14).
    """

    serializer_class = VeterinaryActionSerializer
    queryset = VeterinaryAction.objects.none()  # модель для OpenAPI; данные — get_queryset()
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "vet:read"
    write_permission = "vet:write"
    correct_permission = "vet:correct"

    def get_queryset(self):
        if not self.request.user.tenant_id:
            return VeterinaryAction.objects.none()
        qs = VeterinaryAction.objects.filter(
            tenant=self.request.user.tenant,
        ).select_related("animal__species", "animal__breed", "drug", "recorded_by")

        show_all = self.request.query_params.get("all", "").lower() == "true"
        if not show_all:
            qs = qs.effective()

        animal = self.request.query_params.get("animal")
        if animal:
            qs = qs.filter(animal_id=animal)

        action_type = self.request.query_params.get("action_type")
        if action_type:
            qs = qs.filter(action_type=action_type)

        return qs

    audit_object_type = "VeterinaryAction"

    def perform_create(self, serializer):
        event = serializer.save(
            recorded_by=self.request.user,
            tenant=self.request.user.tenant,
        )
        self._audit("vet_action_created", event)

    def _post_create(self, event):
        """Ветдействие не меняет вес/группу/статус — пересчёт не нужен."""

    def _get_cancel_defaults(self, original):
        return {
            "action_type": original.action_type,
        }


class VetDrugViewSet(viewsets.ModelViewSet):
    """
    Справочник ветпрепаратов.
    RBAC: admin, vet (TABLE 14).
    """

    serializer_class = VetDrugSerializer
    queryset = VetDrug.objects.none()  # модель для OpenAPI; данные — get_queryset()
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "vet:read"
    write_permission = "vet:write"

    def get_queryset(self):
        if not self.request.user.tenant_id:
            return VetDrug.objects.none()
        return VetDrug.objects.filter(tenant=self.request.user.tenant)

    def perform_create(self, serializer):
        serializer.save(tenant=self.request.user.tenant)


class VetScheduleViewSet(viewsets.ModelViewSet):
    """Плановые ветеринарные мероприятия."""

    serializer_class = VetScheduleSerializer
    queryset = VetSchedule.objects.none()  # модель для OpenAPI; данные — get_queryset()
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "vet:read"
    write_permission = "vet:write"

    def get_queryset(self):
        if not self.request.user.tenant_id:
            return VetSchedule.objects.none()
        qs = VetSchedule.objects.filter(
            tenant=self.request.user.tenant,
        ).select_related("animal__species", "housing_group", "drug")

        status = self.request.query_params.get("status")
        if status:
            qs = qs.filter(status=status)

        return qs

    def perform_create(self, serializer):
        serializer.save(
            created_by=self.request.user,
            tenant=self.request.user.tenant,
        )
