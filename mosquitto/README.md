**Русский** | [English](README.en.md)

# Брокер MQTT (IoT-датчики)

Модуль `apps.iot` принимает телеметрию датчиков (весы, термометры, болюсы,
счётчики воды и т. п.) через брокер Eclipse Mosquitto 2.0. Включается профилем
compose `iot` и не нужен хозяйствам без датчиков.

```
датчик ──MQTT──► mosquitto ──► mqtt-consumer (manage.py run_mqtt_consumer) ──► PostgreSQL
                                                     │
                                       «Датчики IoT» в веб-интерфейсе, /api/iot/
```

## Запуск

1. В `.env` задайте пароль приложения и включите проверку брокера:
   ```
   MQTT_ENABLED=True
   MQTT_PASSWORD=<длинный случайный пароль>
   ```
2. Запустите брокер и приём телеметрии:
   ```bash
   docker compose --profile iot up -d
   ```
   При старте брокер создаёт учётную запись приложения (`MQTT_USERNAME`,
   по умолчанию `farm-app`) с правом читать телеметрию всех устройств.
3. Проверка: `GET /api/health/` содержит `"mosquitto": {"status": "ok"}`.

## Подключение устройства

1. Создайте устройство через `POST /api/iot/devices/` или в служебной админке `/admin/`
   (поле `external_id` — идентификатор устройства, например серийный номер). Страница
   «Датчики IoT» показывает устройства, их свежесть и последнюю телеметрию.
2. Выдайте ему учётную запись MQTT:
   ```bash
   docker compose --profile iot exec mqtt-consumer \
       python manage.py mosquitto_provision --tenant <uuid хозяйства> --external-id <external_id> --print-password
   docker compose --profile iot kill -s HUP mosquitto
   ```
   Команда записывает пользователя `device_<external_id>` (в файле хранится только
   хеш пароля) и ACL: устройство может публиковать только в свои топики.
   Сигнал HUP заставляет брокер перечитать файлы без разрыва соединений.
3. Устройство публикует измерения (QoS 1):
   ```
   топик:  farm/<uuid хозяйства>/devices/<external_id>/telemetry/<метрика>
   данные: {"message_id": "<уникальный id>", "value_numeric": 75.4, "unit": "kg",
            "measured_at": "2026-05-01T15:30:00+03:00"}
   ```
   Вместо `value_numeric` можно передать `value_text` (до 200 символов);
   служебные поля устройства — в `raw`. `message_id` защищает от повторной
   записи при переотправке; `measured_at` обязательно с часовым поясом.
   Записи телеметрии неизменяемы (триггер в БД).

## Сеть и шифрование

| Порт | Назначение | По умолчанию |
|---|---|---|
| 1883 | MQTT без шифрования | только `127.0.0.1`; сеть фермы — `MQTT_TCP_BIND=0.0.0.0` и межсетевой экран |
| 8883 | MQTT поверх TLS | выключен; включение — ниже |

Включение TLS: положите `ca.crt`, `broker.crt`, `broker.key` в `mosquitto/certs/`,
скопируйте `mosquitto/config/conf.d/tls.conf.example` в `tls.conf` и выполните
`docker compose --profile iot restart mosquitto`. Сертификаты и `tls.conf`
в git не попадают.

## Где что лежит

| Путь | Содержимое |
|---|---|
| `mosquitto/config/mosquitto.conf` | конфигурация брокера (только чтение в контейнере) |
| `mosquitto/config/start.sh` | подготовка файлов паролей и ACL, запуск брокера |
| том `mqtt_auth` | `passwd` и `aclfile`; общий для брокера и `mqtt-consumer` (группа gid 1883, права 0640) |
| том `mosquitto_data` | сохранённые сессии и очереди QoS 1 |

Смена пароля приложения: измените `MQTT_PASSWORD` в `.env` и выполните
`docker compose --profile iot up -d` (перезапустятся брокер и `mqtt-consumer`).
