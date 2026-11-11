"""
MQTT-консьюмер для телеметрии (Phase 3 §B архитектуры v4.5).

Поток:
    1. Подключение к Mosquitto через paho-mqtt 2.x в MQTT v5.0 mode.
    2. Subscribe на farm/+/devices/+/telemetry/+ с QoS 1 (at-least-once).
    3. На каждое сообщение:
        a. Распарсить topic → tenant_uuid + external_id + metric.
        b. Найти IoTDevice (получить tenant FK + verify статус).
        c. Validate payload через pydantic.
        d. INSERT TelemetryRecord с UniqueConstraint(device, source_message_id) →
           идемпотентность даже при QoS 1 redelivery.
        e. Обновить device.last_seen_at (через queryset.update — без срабатывания
           save() и потенциальных сигналов).
    4. Битые / unknown сообщения → DLQ (structlog event level=warning) +
       Prometheus counter telemetry_ingest_failed_total.

Запуск:
    python manage.py run_mqtt_consumer

В docker-compose поднимается отдельным сервисом `mqtt-consumer` (см. compose).
"""
from __future__ import annotations

import contextlib
import json
import threading
from datetime import UTC, datetime
from typing import Any

import paho.mqtt.client as mqtt
import structlog
from django.conf import settings
from django.db import IntegrityError, transaction
from paho.mqtt.enums import CallbackAPIVersion, MQTTProtocolVersion
from pydantic import ValidationError as PydanticValidationError

from .payload import TelemetryPayload
from .topics import parse_telemetry_topic, telemetry_subscribe_pattern

logger = structlog.get_logger(__name__)


class MQTTConsumer:
    """
    Один экземпляр на процесс (mqtt-consumer контейнер).

    `loop_forever` блокирует main-thread → подходит для management-команды.
    SIGTERM от Docker → mqtt.disconnect() в graceful shutdown.

    Reconnect logic: paho-mqtt 2.x встроенно делает exponential backoff
    при потере соединения. Subscribe восстанавливается в on_connect(), который
    paho вызовет после успешного reconnect.
    """

    def __init__(
        self,
        broker_host: str | None = None,
        broker_port: int | None = None,
        username: str | None = None,
        password: str | None = None,
        use_tls: bool = False,
        ca_path: str | None = None,
        client_id: str = "farm-app-consumer",
    ):
        self.broker_host: str = broker_host or settings.MQTT_BROKER_HOST
        self.broker_port: int = broker_port or settings.MQTT_BROKER_PORT
        self.username: str = username or settings.MQTT_USERNAME
        self.password: str = password or settings.MQTT_PASSWORD
        self.use_tls: bool = use_tls or settings.MQTT_USE_TLS
        self.ca_path: str = ca_path or settings.MQTT_CA_PATH
        self.client_id = client_id

        # MQTT v5 + новейшая callback-API (VERSION2). VERSION1 deprecated с paho 2.x.
        self.client = mqtt.Client(
            callback_api_version=CallbackAPIVersion.VERSION2,
            client_id=client_id,
            protocol=MQTTProtocolVersion.MQTTv5,
        )
        self._stop_event = threading.Event()
        self._configure()

    def _configure(self) -> None:
        if self.username and self.password:
            self.client.username_pw_set(self.username, self.password)
        if self.use_tls and self.ca_path:
            self.client.tls_set(ca_certs=self.ca_path)

        # Reconnect: paho-mqtt 2.x делает встроенный exponential backoff,
        # дополнительно зададим явные пределы: minimum 1с, max 60с.
        self.client.reconnect_delay_set(min_delay=1, max_delay=60)

        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message

    # ----- Lifecycle -----

    def start(self) -> None:
        """Блокирующий запуск (loop_forever). Для management-команды."""
        logger.info(
            "mqtt_consumer_starting",
            host=self.broker_host, port=self.broker_port, client_id=self.client_id,
        )
        self.client.connect(self.broker_host, self.broker_port, keepalive=60)
        try:
            self.client.loop_forever(retry_first_connection=False)
        except KeyboardInterrupt:
            logger.info("mqtt_consumer_keyboard_interrupt")
        finally:
            self.shutdown()

    def shutdown(self) -> None:
        if not self._stop_event.is_set():
            self._stop_event.set()
            with contextlib.suppress(Exception):
                self.client.disconnect()
            logger.info("mqtt_consumer_stopped")

    # ----- Callbacks -----

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code != 0 and getattr(reason_code, "is_failure", False):
            logger.warning("mqtt_connect_failed", reason=str(reason_code))  # paho переподключится сам
            return
        sub_topic = telemetry_subscribe_pattern()
        client.subscribe(sub_topic, qos=1)
        logger.info("mqtt_connected_subscribed", topic=sub_topic)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        # paho сам пытается reconnect; здесь только лог.
        if reason_code:
            logger.warning("mqtt_disconnected", reason=str(reason_code))

    def _on_message(self, client, userdata, msg) -> None:
        """
        Обработка одного MQTT-сообщения. Каждое исключение ловится отдельно
        и НЕ роняет loop_forever — иначе один битый payload остановит ingestion
        для всей фермы.
        """
        try:
            self._handle_message(msg.topic, msg.payload)
        except Exception:  # noqa: BLE001
            # Защита последнего рубежа: даже если внутри _handle упало
            # неожиданно — пишем в лог и продолжаем.
            logger.exception("mqtt_handle_unexpected_failure", topic=msg.topic)

    # ----- Business logic -----

    def _handle_message(self, topic: str, raw_payload: bytes) -> None:
        from apps.iot.models import IoTDevice, TelemetryRecord

        parsed_topic = parse_telemetry_topic(topic)
        if parsed_topic is None:
            logger.warning("mqtt_unknown_topic", topic=topic)
            _record_metric_failure("unknown_topic")
            return

        # Decode JSON
        try:
            payload_dict: dict[str, Any] = json.loads(raw_payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            logger.warning("mqtt_payload_not_json", topic=topic, err=str(exc))
            _record_metric_failure("not_json")
            return

        # Validate payload
        try:
            payload = TelemetryPayload(**payload_dict)
        except PydanticValidationError as exc:
            logger.warning("mqtt_payload_invalid", topic=topic, errors=exc.errors())
            _record_metric_failure("invalid_payload")
            return

        # Resolve device by (tenant_uuid, external_id)
        device = (
            IoTDevice.objects
            .filter(tenant_id=parsed_topic.tenant_uuid, external_id=parsed_topic.external_id)
            .select_related("tenant")
            .first()
        )
        if device is None:
            logger.warning(
                "mqtt_unknown_device",
                tenant_uuid=parsed_topic.tenant_uuid,
                external_id=parsed_topic.external_id,
            )
            _record_metric_failure("unknown_device")
            return
        if device.status == IoTDevice.Status.DECOMMISSIONED:
            logger.info(
                "mqtt_decommissioned_device_ignored",
                device_id=str(device.id),
            )
            _record_metric_failure("decommissioned")
            return

        # Idempotent INSERT: UniqueConstraint(device, source_message_id) ловит дубль.
        try:
            with transaction.atomic():
                record = TelemetryRecord.objects.create(
                    device=device,
                    metric=parsed_topic.metric,
                    value_numeric=payload.value_numeric,
                    value_text=payload.value_text or "",
                    unit=payload.unit or "",
                    raw_payload=payload.raw,
                    source_message_id=payload.message_id,
                    measured_at=payload.measured_at,
                    received_at=datetime.now(tz=UTC),
                    tenant=device.tenant,
                )
                # Денормализуем last_seen_at без срабатывания save() (не надо
                # обновлять updated_at — только один атомарный SQL UPDATE).
                IoTDevice.objects.filter(pk=device.pk).update(
                    last_seen_at=record.received_at,
                )
        except IntegrityError as exc:
            # Дубликат — нормальная ситуация при QoS 1 redelivery после reconnect.
            # Считаем как success (мы уже приняли это сообщение раньше).
            logger.debug(
                "mqtt_duplicate_ignored",
                device_id=str(device.id),
                message_id=payload.message_id,
                err=str(exc),
            )
            _record_metric_duplicate()
            return

        _record_metric_success()
        logger.info(
            "mqtt_telemetry_recorded",
            record_id=str(record.id),
            device_id=str(device.id),
            tenant_id=str(device.tenant_id),
            metric=parsed_topic.metric,
        )


# ---------------------------------------------------------------------------
# Prometheus метрики (Phase 3 §F)
# ---------------------------------------------------------------------------
# Метрики регистрируются только при наличии prometheus_client; иначе тихо no-op
# (например, в unit-тестах с EAGER=1 broker не нужен).

try:
    from prometheus_client import Counter

    _ingest_total = Counter(
        "telemetry_ingest_total",
        "Number of successfully ingested telemetry messages",
    )
    _ingest_failed = Counter(
        "telemetry_ingest_failed_total",
        "Number of failed telemetry ingest attempts",
        ["reason"],
    )
    _ingest_duplicate = Counter(
        "telemetry_ingest_duplicate_total",
        "Number of duplicate (idempotency-blocked) telemetry messages",
    )

    def _record_metric_success() -> None:
        _ingest_total.inc()

    def _record_metric_failure(reason: str) -> None:
        _ingest_failed.labels(reason=reason).inc()

    def _record_metric_duplicate() -> None:
        _ingest_duplicate.inc()
except ImportError:
    def _record_metric_success() -> None: pass
    def _record_metric_failure(reason: str) -> None: pass  # noqa: ARG001
    def _record_metric_duplicate() -> None: pass

