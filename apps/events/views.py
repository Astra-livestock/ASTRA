from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated

from apps.accounts.permissions import TenantPermission
from apps.accounts.services import log_action
from apps.core.services import mark_cancelled, mark_corrected, update_animal_weight

from .models import CullingDecision, TransferRecord, WeighingRecord
from .serializers import (
    CullingDecisionSerializer,
    TransferRecordSerializer,
    WeighingRecordSerializer,
)


class BaseEventViewSet(viewsets.ModelViewSet):
    """Общая логика для всех event-viewsets."""

    permission_classes = [IsAuthenticated, TenantPermission]

    def get_queryset(self):
        if not self.request.user.tenant_id:
            return self.model.objects.none()
        qs = self.model.objects.filter(tenant=self.request.user.tenant).select_related(
            "animal", "recorded_by",
        )
        # Фильтр: только актуальные или все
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
        # Correction policy: помечаем оригинал как неактуальный
        if event.correction_of_id:
            mark_corrected(event.correction_of, event)
        if event.cancels_id:
            mark_cancelled(event.cancels, event)

        self._post_create(event)

        log_action(
            user=self.request.user,
            action=f"{self.model.__name__.lower()}_created",
            object_type=self.model.__name__,
            object_id=event.id,
            ip_address=self.request.META.get("REMOTE_ADDR"),
        )

    def _post_create(self, event):
        """Хук для дополнительных действий после создания."""
        pass


class WeighingRecordViewSet(BaseEventViewSet):
    model = WeighingRecord
    serializer_class = WeighingRecordSerializer

    def _post_create(self, event):
        if event.is_effective:
            update_animal_weight(event.animal, event.weight)


class TransferRecordViewSet(BaseEventViewSet):
    model = TransferRecord
    serializer_class = TransferRecordSerializer

    def _post_create(self, event):
        if event.is_effective:
            from apps.core.services import transfer_animal
            # transfer_animal создаёт AnimalGroupHistory, но т.к. TransferRecord уже создан
            # мы просто обновляем current_group
            event.animal.current_group = event.to_group
            event.animal.save(update_fields=["current_group", "updated_at"])


class CullingDecisionViewSet(BaseEventViewSet):
    model = CullingDecision
    serializer_class = CullingDecisionSerializer

    def _post_create(self, event):
        if event.is_effective:
            event.animal.status = "culled"
            event.animal.save(update_fields=["status", "updated_at"])
