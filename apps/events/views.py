from rest_framework.permissions import IsAuthenticated

from apps.accounts.permissions import RBACPermission, TenantPermission
from apps.accounts.services import log_action
from apps.core.viewsets import ImmutableEventViewSet

from .models import CullingDecision, TransferRecord, WeighingRecord
from .serializers import (
    CullingDecisionSerializer,
    TransferRecordSerializer,
    WeighingRecordSerializer,
)


class BaseEventViewSet(ImmutableEventViewSet):
    """Общая логика для всех event-viewsets."""

    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]

    def get_queryset(self):
        if not self.request.user.tenant_id:
            return self.model.objects.none()
        qs = self.model.objects.filter(tenant=self.request.user.tenant).select_related(
            "animal", "recorded_by",
        )
        show_all = self.request.query_params.get("all", "").lower() == "true"
        if not show_all:
            qs = qs.filter(is_effective=True)
        animal = self.request.query_params.get("animal")
        if animal:
            qs = qs.filter(animal_id=animal)
        return qs

    def perform_create(self, serializer):
        event = serializer.save(
            recorded_by=self.request.user,
            tenant=self.request.user.tenant,
        )

        if event.correction_of_id:
            from apps.core.services import mark_corrected
            mark_corrected(event.correction_of, event)

        self._post_create(event)

        log_action(
            user=self.request.user,
            action=f"{self.model.__name__.lower()}_created",
            object_type=self.model.__name__,
            object_id=event.id,
            ip_address=self.request.META.get("REMOTE_ADDR"),
        )

    def _post_create(self, event):
        """Хук для действий после создания — пересчёт состояния."""
        if event.is_effective:
            from apps.core.services import EffectiveStateService
            EffectiveStateService.recalculate_animal(event.animal)


class WeighingRecordViewSet(BaseEventViewSet):
    model = WeighingRecord
    serializer_class = WeighingRecordSerializer
    read_permission = "weighing:read"
    write_permission = "weighing:write"

    def _post_create(self, event):
        if event.is_effective:
            from apps.core.services import EffectiveStateService
            EffectiveStateService.recalculate_animal(event.animal)


class TransferRecordViewSet(BaseEventViewSet):
    model = TransferRecord
    serializer_class = TransferRecordSerializer
    read_permission = "transfer:read"
    write_permission = "transfer:write"

    def _post_create(self, event):
        if event.is_effective:
            from apps.core.services import EffectiveStateService
            EffectiveStateService.recalculate_animal(event.animal)
            EffectiveStateService.ensure_group_history(event)

    def _get_cancel_defaults(self, original):
        return {
            "to_group": str(original.to_group_id),
        }


class CullingDecisionViewSet(BaseEventViewSet):
    model = CullingDecision
    serializer_class = CullingDecisionSerializer
    read_permission = "animal:read"
    write_permission = "animal:cull"

    def _post_create(self, event):
        if event.is_effective:
            from apps.core.services import EffectiveStateService
            EffectiveStateService.recalculate_animal(event.animal)

    def _get_cancel_defaults(self, original):
        return {
            "reason": original.reason,
        }
