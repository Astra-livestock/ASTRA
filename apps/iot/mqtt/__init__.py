"""
MQTT-слой Phase 3.

`consumer`  — paho-mqtt 2.x loop_forever() демон: подписан на farm/+/devices/+/telemetry/+,
              парсит payload, сохраняет TelemetryRecord, пушит в Channel layer.
`payload`   — pydantic-схемы для контракта с устройствами; защищают от мусора.
`topics`    — топологизация: parse/build для farm/<tenant>/devices/<external_id>/telemetry/<metric>.
"""
