"""
Phase 3 §B IoT — модели + API: regressions.

Покрывает архитектурные инварианты:
    1. TelemetryRecord immutable (Model.save raises на update, delete всегда raises).
    2. Идемпотентность ingestion: UniqueConstraint(device, source_message_id).
    3. RBAC: viewer не пишет IoTDevice; только admin/zootech.
    4. Tenant isolation: cross-tenant FK в location/housing_group отвергается.
    5. TelemetryRecord write через API запрещён (только GET).
"""
import uuid
from datetime import UTC, datetime

import pytest
from django.db import IntegrityError
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.tests.factories import LocationFactory, SpeciesFactory
from apps.iot.models import IoTDevice, TelemetryRecord
from apps.iot.tests.factories import IoTDeviceFactory, TelemetryRecordFactory

# ---------------------------------------------------------------------------
# 1. TelemetryRecord immutability
# ---------------------------------------------------------------------------

@pytest.mark.django_db
class TestTelemetryImmutability:
    def test_save_after_create_raises(self):
        rec = TelemetryRecordFactory()
        rec.value_numeric = 999
        with pytest.raises(ValueError, match="immutable"):
            rec.save()

    def test_delete_always_raises(self):
        rec = TelemetryRecordFactory()
        with pytest.raises(ValueError, match="запрещено"):
            rec.delete()

    def test_create_allowed(self):
        rec = TelemetryRecordFactory()
        assert rec.pk is not None

    def test_queryset_update_blocked_by_db_trigger(self):
        """
        Phase 3 (P1): после установки PostgreSQL-триггера в миграции
        iot/0002_appendonly_triggers даже QuerySet.update() блокируется на
        DB-уровне. Этот тест документирует усиление защиты по сравнению с
        предыдущим Python-only enforcement.

        На не-PostgreSQL триггер не устанавливается — старое bypass-поведение
        сохраняется (но в проекте PostgreSQL обязателен — см. test settings).
        """
        from django.db import connection
        rec = TelemetryRecordFactory()
        if connection.vendor == "postgresql":
            with pytest.raises(Exception, match="append-only"):
                TelemetryRecord.objects.filter(pk=rec.pk).update(unit="g")
        else:
            TelemetryRecord.objects.filter(pk=rec.pk).update(unit="g")
            rec.refresh_from_db()
            assert rec.unit == "g"


# ---------------------------------------------------------------------------
# 2. Идемпотентность ingestion
# ---------------------------------------------------------------------------

@pytest.mark.django_db
class TestTelemetryIdempotency:
    def test_unique_device_message_id(self):
        device = IoTDeviceFactory()
        msg_id = str(uuid.uuid4())
        TelemetryRecordFactory(device=device, source_message_id=msg_id)
        with pytest.raises(IntegrityError):
            TelemetryRecordFactory(device=device, source_message_id=msg_id)

    def test_same_message_id_different_devices_ok(self):
        # Разные устройства могут давать совпадающие message_id (теоретически),
        # constraint защищает только от дублей на одном устройстве.
        msg_id = str(uuid.uuid4())
        d1 = IoTDeviceFactory()
        d2 = IoTDeviceFactory(tenant=d1.tenant)
        TelemetryRecordFactory(device=d1, source_message_id=msg_id)
        # Второй создание с тем же msg_id, но другим device — OK.
        rec2 = TelemetryRecordFactory(device=d2, source_message_id=msg_id)
        assert rec2.pk is not None


# ---------------------------------------------------------------------------
# 3. RBAC: viewer не пишет IoTDevice
# ---------------------------------------------------------------------------

@pytest.mark.django_db
class TestIoTDeviceRBAC:
    def setup_method(self):
        self.tenant = TenantFactory()
        self.species = SpeciesFactory()
        self.client = APIClient()

    def _payload(self):
        return {
            "external_id": "AA:BB:CC:DD:EE:01",
            "name": "Test scale",
            "device_type": "weight_scale",
            "status": "active",
        }

    def test_admin_can_create(self):
        admin = UserFactory(tenant=self.tenant, role="admin")
        self.client.force_authenticate(user=admin)
        resp = self.client.post("/api/iot/devices/", self._payload(), format="json")
        assert resp.status_code == 201
        assert IoTDevice.objects.filter(tenant=self.tenant).count() == 1

    def test_zootech_can_create(self):
        zoot = UserFactory(tenant=self.tenant, role="zootech")
        self.client.force_authenticate(user=zoot)
        resp = self.client.post("/api/iot/devices/", self._payload(), format="json")
        assert resp.status_code == 201

    def test_vet_cannot_write(self):
        vet = UserFactory(tenant=self.tenant, role="vet")
        self.client.force_authenticate(user=vet)
        resp = self.client.post("/api/iot/devices/", self._payload(), format="json")
        assert resp.status_code == 403

    def test_viewer_cannot_write(self):
        viewer = UserFactory(tenant=self.tenant, role="viewer")
        self.client.force_authenticate(user=viewer)
        resp = self.client.post("/api/iot/devices/", self._payload(), format="json")
        assert resp.status_code == 403

    def test_viewer_can_read(self):
        IoTDeviceFactory(tenant=self.tenant)
        viewer = UserFactory(tenant=self.tenant, role="viewer")
        self.client.force_authenticate(user=viewer)
        resp = self.client.get("/api/iot/devices/")
        assert resp.status_code == 200
        assert resp.json()["count"] == 1

    def test_support_cannot_read_iot(self):
        IoTDeviceFactory(tenant=self.tenant)
        support = UserFactory(tenant=self.tenant, role="support")
        self.client.force_authenticate(user=support)
        resp = self.client.get("/api/iot/devices/")
        assert resp.status_code == 403


# ---------------------------------------------------------------------------
# 4. Tenant isolation
# ---------------------------------------------------------------------------

@pytest.mark.django_db
class TestIoTTenantIsolation:
    def setup_method(self):
        self.tenant_a = TenantFactory()
        self.tenant_b = TenantFactory()
        self.client = APIClient()

    def test_devices_filtered_by_tenant(self):
        IoTDeviceFactory(tenant=self.tenant_a, name="A-scale")
        IoTDeviceFactory(tenant=self.tenant_b, name="B-scale")
        admin_a = UserFactory(tenant=self.tenant_a, role="admin")
        self.client.force_authenticate(user=admin_a)

        resp = self.client.get("/api/iot/devices/")
        names = [d["name"] for d in resp.json()["results"]]
        assert "A-scale" in names
        assert "B-scale" not in names

    def test_cross_tenant_location_rejected(self):
        loc_b = LocationFactory(tenant=self.tenant_b)
        admin_a = UserFactory(tenant=self.tenant_a, role="admin")
        self.client.force_authenticate(user=admin_a)

        resp = self.client.post(
            "/api/iot/devices/",
            {
                "external_id": "X",
                "name": "Cross",
                "device_type": "weight_scale",
                "status": "active",
                "location": str(loc_b.id),
            },
            format="json",
        )
        # TenantFilteredSerializerMixin отрезает чужие location → DRF выдаст
        # ошибку валидации FK ("Invalid pk").
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# 5. TelemetryRecord write через API запрещён
# ---------------------------------------------------------------------------

@pytest.mark.django_db
class TestTelemetryAPIReadOnly:
    def setup_method(self):
        self.tenant = TenantFactory()
        self.admin = UserFactory(tenant=self.tenant, role="admin")
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def test_post_telemetry_returns_405(self):
        device = IoTDeviceFactory(tenant=self.tenant)
        resp = self.client.post(
            "/api/iot/telemetry/",
            {
                "device": str(device.id),
                "metric": "weight_kg",
                "value_numeric": "75.4",
                "source_message_id": str(uuid.uuid4()),
                "measured_at": datetime.now(tz=UTC).isoformat(),
            },
            format="json",
        )
        # ListView+RetrieveView без CreateModelMixin → 405 Method Not Allowed
        assert resp.status_code == 405

    def test_get_telemetry_works(self):
        device = IoTDeviceFactory(tenant=self.tenant)
        TelemetryRecordFactory(device=device, value_numeric=42.0)
        resp = self.client.get("/api/iot/telemetry/")
        assert resp.status_code == 200
        assert resp.json()["count"] == 1
        assert float(resp.json()["results"][0]["value_numeric"]) == 42.0

    def test_telemetry_filtered_by_tenant(self):
        d_a = IoTDeviceFactory(tenant=self.tenant)
        TelemetryRecordFactory(device=d_a, value_numeric=10.0)

        other = TenantFactory()
        d_b = IoTDeviceFactory(tenant=other)
        TelemetryRecordFactory(device=d_b, value_numeric=20.0)

        resp = self.client.get("/api/iot/telemetry/")
        assert resp.json()["count"] == 1
