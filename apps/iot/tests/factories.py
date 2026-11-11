"""factory_boy фабрики для IoT-тестов (Phase 3)."""
import uuid
from datetime import UTC, datetime

import factory

from apps.accounts.tests.factories import TenantFactory
from apps.iot.models import IoTDevice, TelemetryRecord


class IoTDeviceFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = IoTDevice

    external_id = factory.Sequence(lambda n: f"AA:BB:CC:DD:EE:{n:02X}")
    name = factory.Sequence(lambda n: f"Sensor #{n}")
    device_type = "weight_scale"
    status = "active"
    tenant = factory.SubFactory(TenantFactory)


class TelemetryRecordFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = TelemetryRecord

    device = factory.SubFactory(IoTDeviceFactory)
    metric = "weight_kg"
    value_numeric = factory.Sequence(lambda n: 50.0 + n * 0.1)
    unit = "kg"
    source_message_id = factory.LazyFunction(lambda: str(uuid.uuid4()))
    measured_at = factory.LazyFunction(lambda: datetime.now(tz=UTC))
    tenant = factory.LazyAttribute(lambda o: o.device.tenant)
