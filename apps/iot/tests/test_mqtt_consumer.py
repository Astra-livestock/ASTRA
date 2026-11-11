"""
Phase 3 §B — MQTT consumer regressions.

Тестируем _handle_message напрямую (минуя сетевой paho-loop):
    - валидный topic + valid payload → TelemetryRecord создан, last_seen_at обновлён
    - неверный JSON → DLQ-лог, нет записи
    - payload без message_id → DLQ
    - неизвестное устройство → DLQ
    - duplicate message_id → IntegrityError ловится, нет дубля
    - decommissioned устройство → игнорируется
    - топик не подходит под parse → DLQ
"""
import json
import uuid
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from apps.accounts.tests.factories import TenantFactory
from apps.iot.models import IoTDevice, TelemetryRecord
from apps.iot.mqtt.consumer import MQTTConsumer
from apps.iot.mqtt.topics import build_telemetry_topic, parse_telemetry_topic
from apps.iot.tests.factories import IoTDeviceFactory


def _payload(value=42.0, message_id=None) -> bytes:
    return json.dumps({
        "message_id": message_id or str(uuid.uuid4()),
        "measured_at": datetime.now(tz=UTC).isoformat(),
        "value_numeric": value,
        "unit": "kg",
        "raw": {},
    }).encode("utf-8")


@pytest.fixture
def consumer():
    """MQTTConsumer без реального connect — просто объект для вызова _handle_message."""
    c = MQTTConsumer.__new__(MQTTConsumer)  # bypass __init__
    c.client = MagicMock()  # paho client — не нужен для unit
    return c


# ---------------------------------------------------------------------------
# Topic parsing
# ---------------------------------------------------------------------------

class TestTopicParsing:
    def test_valid_topic(self):
        t = "farm/abc-123/devices/sensor-01/telemetry/weight_kg"
        parsed = parse_telemetry_topic(t)
        assert parsed is not None
        assert parsed.tenant_uuid == "abc-123"
        assert parsed.external_id == "sensor-01"
        assert parsed.metric == "weight_kg"

    def test_wrong_prefix(self):
        assert parse_telemetry_topic("xfarm/a/devices/b/telemetry/c") is None

    def test_too_few_segments(self):
        assert parse_telemetry_topic("farm/a/devices/b") is None

    def test_too_many_segments(self):
        assert parse_telemetry_topic("farm/a/devices/b/telemetry/c/extra") is None

    def test_state_topic_returns_none(self):
        # farm/a/devices/b/state — корректный тип сообщения, но не телеметрия.
        assert parse_telemetry_topic("farm/a/devices/b/state") is None

    def test_build_roundtrip(self):
        t = build_telemetry_topic("tenant-uuid", "ext-id", "weight_kg")
        parsed = parse_telemetry_topic(t)
        assert parsed.tenant_uuid == "tenant-uuid"


# ---------------------------------------------------------------------------
# Payload validation
# ---------------------------------------------------------------------------

@pytest.mark.django_db
class TestHandleMessageValidation:
    def test_invalid_json_no_record(self, consumer):
        device = IoTDeviceFactory()
        topic = build_telemetry_topic(str(device.tenant_id), device.external_id, "weight_kg")
        consumer._handle_message(topic, b"not-a-json")
        assert TelemetryRecord.objects.filter(device=device).count() == 0

    def test_missing_message_id_no_record(self, consumer):
        device = IoTDeviceFactory()
        topic = build_telemetry_topic(str(device.tenant_id), device.external_id, "weight_kg")
        # message_id отсутствует → pydantic упадёт.
        bad = json.dumps({
            "measured_at": datetime.now(tz=UTC).isoformat(),
            "value_numeric": 10.0,
        }).encode()
        consumer._handle_message(topic, bad)
        assert TelemetryRecord.objects.filter(device=device).count() == 0

    def test_empty_value_no_record(self, consumer):
        device = IoTDeviceFactory()
        topic = build_telemetry_topic(str(device.tenant_id), device.external_id, "weight_kg")
        bad = json.dumps({
            "message_id": str(uuid.uuid4()),
            "measured_at": datetime.now(tz=UTC).isoformat(),
            "value_text": "",  # пусто, value_numeric не указан → отказ
        }).encode()
        consumer._handle_message(topic, bad)
        assert TelemetryRecord.objects.filter(device=device).count() == 0

    def test_naive_measured_at_rejected(self, consumer):
        device = IoTDeviceFactory()
        topic = build_telemetry_topic(str(device.tenant_id), device.external_id, "weight_kg")
        bad = json.dumps({
            "message_id": str(uuid.uuid4()),
            "measured_at": "2026-05-01T12:00:00",  # naive — отказ
            "value_numeric": 10.0,
        }).encode()
        consumer._handle_message(topic, bad)
        assert TelemetryRecord.objects.filter(device=device).count() == 0


# ---------------------------------------------------------------------------
# Happy path + idempotency
# ---------------------------------------------------------------------------

@pytest.mark.django_db
class TestHandleMessageHappyPath:
    def test_valid_message_creates_record(self, consumer):
        device = IoTDeviceFactory()
        topic = build_telemetry_topic(str(device.tenant_id), device.external_id, "weight_kg")
        consumer._handle_message(topic, _payload(value=75.5))

        rec = TelemetryRecord.objects.get(device=device)
        assert float(rec.value_numeric) == 75.5
        assert rec.metric == "weight_kg"
        assert rec.tenant_id == device.tenant_id

    def test_duplicate_message_id_idempotent(self, consumer):
        device = IoTDeviceFactory()
        topic = build_telemetry_topic(str(device.tenant_id), device.external_id, "weight_kg")
        msg_id = str(uuid.uuid4())

        consumer._handle_message(topic, _payload(value=10.0, message_id=msg_id))
        consumer._handle_message(topic, _payload(value=20.0, message_id=msg_id))  # дубль

        # Только одна запись, и она с первым value (дубль был отвергнут).
        recs = TelemetryRecord.objects.filter(device=device)
        assert recs.count() == 1
        assert float(recs.first().value_numeric) == 10.0

    def test_last_seen_at_updated(self, consumer):
        device = IoTDeviceFactory()
        assert device.last_seen_at is None
        topic = build_telemetry_topic(str(device.tenant_id), device.external_id, "weight_kg")
        consumer._handle_message(topic, _payload())

        device.refresh_from_db()
        assert device.last_seen_at is not None


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------

@pytest.mark.django_db
class TestHandleMessageEdgeCases:
    def test_unknown_device_skipped(self, consumer):
        tenant = TenantFactory()
        # Устройство не создано в БД — есть только в topic.
        topic = build_telemetry_topic(str(tenant.id), "unknown-mac", "weight_kg")
        consumer._handle_message(topic, _payload())
        assert TelemetryRecord.objects.count() == 0

    def test_decommissioned_device_skipped(self, consumer):
        device = IoTDeviceFactory(status=IoTDevice.Status.DECOMMISSIONED)
        topic = build_telemetry_topic(str(device.tenant_id), device.external_id, "weight_kg")
        consumer._handle_message(topic, _payload())
        assert TelemetryRecord.objects.filter(device=device).count() == 0

    def test_unknown_topic_skipped(self, consumer):
        # Topic, который не подходит под farm/<tenant>/devices/<id>/telemetry/<metric>
        consumer._handle_message("$SYS/broker/uptime", b"123")
        assert TelemetryRecord.objects.count() == 0
