from rest_framework.permissions import IsAuthenticated

from apps.accounts.permissions import RBACPermission, TenantPermission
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
    select_related_fields: tuple[str, ...] = ("animal__species", "animal__breed", "recorded_by")

    def get_queryset(self):
        if not self.request.user.tenant_id:
            return self.model.objects.none()
        qs = self.model.objects.filter(tenant=self.request.user.tenant).select_related(
            *self.select_related_fields,
        )
        show_all = self.request.query_params.get("all", "").lower() == "true"
        if not show_all:
            # «Действующие»: без заменённых и без самих событий-отмен
            qs = qs.effective()
        animal = self.request.query_params.get("animal")
        if animal:
            qs = qs.filter(animal_id=animal)
        return qs.order_by("-event_date", "-created_at")

    def perform_create(self, serializer):
        from apps.core.services import after_event_created

        event = serializer.save(
            recorded_by=self.request.user,
            tenant=self.request.user.tenant,
        )
        after_event_created(event, self.request)


class WeighingRecordViewSet(BaseEventViewSet):
    model = WeighingRecord
    queryset = WeighingRecord.objects.none()  # модель для OpenAPI; данные — get_queryset()
    serializer_class = WeighingRecordSerializer
    read_permission = "weighing:read"
    write_permission = "weighing:write"
    correct_permission = "weighing:correct"

    def _get_cancel_defaults(self, original):
        # weight обязателен в модели; у отмены он копируется из исходного
        return {"weight": str(original.weight)}


class TransferRecordViewSet(BaseEventViewSet):
    model = TransferRecord
    queryset = TransferRecord.objects.none()  # модель для OpenAPI; данные — get_queryset()
    serializer_class = TransferRecordSerializer
    read_permission = "transfer:read"
    write_permission = "transfer:write"
    correct_permission = "transfer:correct"
    select_related_fields = BaseEventViewSet.select_related_fields + ("from_group", "to_group")

    def _post_create(self, event):
        super()._post_create(event)
        if event.is_effective:
            from apps.core.services import EffectiveStateService
            EffectiveStateService.ensure_group_history(event)

    def _get_cancel_defaults(self, original):
        defaults = {"to_group": str(original.to_group_id)}
        if original.from_group_id:
            defaults["from_group"] = str(original.from_group_id)
        return defaults


class CullingDecisionViewSet(BaseEventViewSet):
    model = CullingDecision
    queryset = CullingDecision.objects.none()  # модель для OpenAPI; данные — get_queryset()
    serializer_class = CullingDecisionSerializer
    read_permission = "animal:read"
    write_permission = "animal:cull"
    correct_permission = "animal:cull"

    def _get_cancel_defaults(self, original):
        return {"reason": original.reason}
