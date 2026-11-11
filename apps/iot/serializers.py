"""
DRF-сериализаторы для IoT-домена (Phase 3).

Принципы:
    - IoTDevice — full CRUD через API (admin/zootech).
    - TelemetryRecord — read-only через API; write только через MQTT-консьюмер.
    - Tenant isolation на уровне queryset через TenantFilteredSerializerMixin
      (apps.core.mixins).
"""
from rest_framework import serializers

from apps.core.mixins import TenantFilteredSerializerMixin

from .models import IoTDevice, TelemetryRecord


class IoTDeviceSerializer(TenantFilteredSerializerMixin, serializers.ModelSerializer):
    tenant_filtered_fields = {
        "location": "core.Location",
        "housing_group": "core.HousingGroup",
    }

    location_name = serializers.CharField(source="location.name", read_only=True)
    housing_group_name = serializers.CharField(source="housing_group.name", read_only=True)
    device_type_display = serializers.CharField(source="get_device_type_display", read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)

    class Meta:
        model = IoTDevice
        fields = [
            "id", "external_id", "name",
            "device_type", "device_type_display",
            "status", "status_display",
            "location", "location_name",
            "housing_group", "housing_group_name",
            "firmware_version",
            "last_seen_at", "metadata",
            "tenant", "created_at", "updated_at",
        ]
        read_only_fields = ("id", "tenant", "last_seen_at", "created_at", "updated_at")


class TelemetryRecordSerializer(serializers.ModelSerializer):
    """
    Read-only сериализатор. Запись в TelemetryRecord идёт ТОЛЬКО через
    MQTT-консьюмер (apps.iot.mqtt.consumer). API для write никогда не
    публикуется — телеметрия должна попадать в систему только из
    устройств, не из ручных POST'ов.
    """

    device_name = serializers.CharField(source="device.name", read_only=True)
    device_external_id = serializers.CharField(source="device.external_id", read_only=True)
    metric_display = serializers.CharField(source="get_metric_display", read_only=True)

    class Meta:
        model = TelemetryRecord
        fields = [
            "id",
            "device", "device_name", "device_external_id",
            "metric", "metric_display",
            "value_numeric", "value_text", "unit",
            "raw_payload", "source_message_id",
            "measured_at", "received_at",
            "tenant",
        ]
        read_only_fields = fields  # вся модель read-only через API
