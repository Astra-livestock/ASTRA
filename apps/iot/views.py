"""
DRF ViewSets для IoT-домена (Phase 3).

IoTDeviceViewSet     — full CRUD для admin/zootech.
TelemetryRecordViewSet — read-only список/детали; write идёт ТОЛЬКО через MQTT.

Все ViewSet'ы:
    - tenant-scoped get_queryset
    - permission_classes [IsAuthenticated, TenantPermission, RBACPermission]
    - read/write_permission атрибуты для RBACPermission
    - has_object_permission через RBACPermission проверяет obj.tenant_id
"""
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import mixins, viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated

from apps.accounts.permissions import RBACPermission, TenantPermission

from .models import IoTDevice, TelemetryRecord
from .serializers import IoTDeviceSerializer, TelemetryRecordSerializer


class IoTDeviceViewSet(viewsets.ModelViewSet):
    """
    Управление устройствами фермы (Phase 3 §B).

    Не immutable: оператор может переименовать датчик, поменять локацию,
    перевести в обслуживание. Удаление физически разрешено только если
    у устройства нет привязанной телеметрии (FK PROTECT в TelemetryRecord);
    в норме decommissioned-статус достаточен.
    """

    serializer_class = IoTDeviceSerializer
    permission_classes = [
        IsAuthenticated, TenantPermission, RBACPermission,
    ]
    read_permission = "iot:read"
    write_permission = "iot:write"

    def get_queryset(self):
        tenant = getattr(self.request.user, "tenant", None)
        qs = IoTDevice.objects.select_related("location", "housing_group", "tenant")
        if tenant is None:
            return qs.none()
        qs = qs.filter(tenant=tenant)

        device_type = self.request.query_params.get("type")
        if device_type:
            qs = qs.filter(device_type=device_type)
        status_filter = self.request.query_params.get("status")
        if status_filter:
            qs = qs.filter(status=status_filter)
        return qs.order_by("-created_at")

    def perform_create(self, serializer):
        # tenant навязывается из request.user — клиент в payload не контролирует.
        instance = serializer.save(tenant=self.request.user.tenant)
        try:
            instance.full_clean(validate_unique=False)
        except DjangoValidationError as exc:
            instance.delete()
            raise ValidationError(
                exc.message_dict if hasattr(exc, "message_dict") else exc.messages
            ) from exc

    def perform_update(self, serializer):
        instance = serializer.save()
        try:
            instance.full_clean(validate_unique=False)
        except DjangoValidationError as exc:
            raise ValidationError(
                exc.message_dict if hasattr(exc, "message_dict") else exc.messages
            ) from exc


class TelemetryRecordViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """
    Read-only ListView/RetrieveView для исторической телеметрии.

    Write-операций НЕТ намеренно: телеметрия попадает в систему только через
    MQTT-консьюмер (apps.iot.mqtt.consumer). Любая возможность создавать запись
    через API дала бы оператору фальсифицировать измерения, что разрушает
    audit trail в духе immutability §3.2.
    """

    serializer_class = TelemetryRecordSerializer
    permission_classes = [
        IsAuthenticated, TenantPermission, RBACPermission,
    ]
    read_permission = "telemetry:read"
    write_permission = "telemetry:read"  # write нет; для совместимости с RBACPermission

    def get_queryset(self):
        tenant = getattr(self.request.user, "tenant", None)
        qs = TelemetryRecord.objects.select_related("device", "tenant")
        if tenant is None:
            return qs.none()
        qs = qs.filter(tenant=tenant)

        # Фильтры query-params: ?device=<uuid>&metric=weight_kg&since=2026-05-01
        device_id = self.request.query_params.get("device")
        if device_id:
            qs = qs.filter(device_id=device_id)
        metric = self.request.query_params.get("metric")
        if metric:
            qs = qs.filter(metric=metric)
        since = self.request.query_params.get("since")
        if since:
            qs = qs.filter(measured_at__gte=since)
        until = self.request.query_params.get("until")
        if until:
            qs = qs.filter(measured_at__lte=until)
        return qs.order_by("-measured_at")
