"""
Структура MQTT-топиков IoT.

Формат:
    farm/<tenant_uuid>/devices/<device_external_id>/telemetry/<metric>
    farm/<tenant_uuid>/devices/<device_external_id>/state
    farm/<tenant_uuid>/commands/<device_external_id>

Этот модуль — единственное место в коде, где формируется и парсится topic-string.
Любое изменение схемы должно идти через него + тесты.
"""
from __future__ import annotations

from dataclasses import dataclass

TOPIC_PREFIX = "farm"


@dataclass(frozen=True)
class TelemetryTopic:
    """Распарсенный topic farm/<tenant>/devices/<external_id>/telemetry/<metric>."""

    tenant_uuid: str
    external_id: str
    metric: str


def build_telemetry_topic(tenant_uuid: str, external_id: str, metric: str) -> str:
    return f"{TOPIC_PREFIX}/{tenant_uuid}/devices/{external_id}/telemetry/{metric}"


def parse_telemetry_topic(topic: str) -> TelemetryTopic | None:
    """
    Возвращает TelemetryTopic при совпадении формата, иначе None.

    Не падаем на мусоре — Mosquitto subscribe wildcard может пропускать
    близкие, но не нужные нам topic'ы (state, commands), их пропускает.
    """
    parts = topic.split("/")
    if len(parts) != 6:
        return None
    if parts[0] != TOPIC_PREFIX or parts[2] != "devices" or parts[4] != "telemetry":
        return None
    tenant_uuid = parts[1]
    external_id = parts[3]
    metric = parts[5]
    if not (tenant_uuid and external_id and metric):
        return None
    return TelemetryTopic(tenant_uuid=tenant_uuid, external_id=external_id, metric=metric)


def telemetry_subscribe_pattern() -> str:
    """Wildcard для подписки консьюмера: одна подписка на все tenant'ы и устройства."""
    return f"{TOPIC_PREFIX}/+/devices/+/telemetry/+"
