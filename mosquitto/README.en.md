[Русский](README.md) | **English**

# MQTT broker (IoT sensors)

The `apps.iot` module receives telemetry from sensors (scales, thermometers,
boluses, water meters and so on) through the Eclipse Mosquitto 2.0 broker. It is
enabled by the `iot` compose profile and is not needed by farms without sensors.

```
sensor ──MQTT──► mosquitto ──► mqtt-consumer (manage.py run_mqtt_consumer) ──► PostgreSQL
                                                     │
                                       "IoT sensors" in the web interface, /api/iot/
```

## Start

1. In `.env`, set the application password and enable the broker check:
   ```
   MQTT_ENABLED=True
   MQTT_PASSWORD=<long random password>
   ```
2. Start the broker and telemetry ingestion:
   ```bash
   docker compose --profile iot up -d
   ```
   On start the broker creates the application account (`MQTT_USERNAME`,
   `farm-app` by default) with permission to read the telemetry of every device.
3. Check: `GET /api/health/` contains `"mosquitto": {"status": "ok"}`.

## Connecting a device

1. Create the device with `POST /api/iot/devices/` or in the admin site `/admin/`
   (the `external_id` field is the device identifier, for example its serial
   number). The "IoT sensors" page shows the devices, how fresh their data is and
   the latest telemetry.
2. Issue it an MQTT account:
   ```bash
   docker compose --profile iot exec mqtt-consumer \
       python manage.py mosquitto_provision --tenant <farm uuid> --external-id <external_id> --print-password
   docker compose --profile iot kill -s HUP mosquitto
   ```
   The command writes the user `device_<external_id>` (the file stores only the
   password hash) and an ACL: the device can publish only to its own topics.
   The HUP signal makes the broker reread the files without dropping connections.
3. The device publishes measurements (QoS 1):
   ```
   topic: farm/<farm uuid>/devices/<external_id>/telemetry/<metric>
   data:  {"message_id": "<unique id>", "value_numeric": 75.4, "unit": "kg",
           "measured_at": "2026-05-01T15:30:00+03:00"}
   ```
   Instead of `value_numeric` you can send `value_text` (up to 200 characters);
   device service fields go into `raw`. `message_id` prevents a duplicate record
   when a message is resent; `measured_at` must include a time zone. Telemetry
   records are immutable (a database trigger).

## Network and encryption

| Port | Purpose | Default |
|---|---|---|
| 1883 | MQTT without encryption | `127.0.0.1` only; for the farm network set `MQTT_TCP_BIND=0.0.0.0` and use a firewall |
| 8883 | MQTT over TLS | off; see below to enable |

To enable TLS, put `ca.crt`, `broker.crt` and `broker.key` into `mosquitto/certs/`,
copy `mosquitto/config/conf.d/tls.conf.example` to `tls.conf` and run
`docker compose --profile iot restart mosquitto`. Certificates and `tls.conf`
are not committed to git.

## Where things are

| Path | Contents |
|---|---|
| `mosquitto/config/mosquitto.conf` | broker configuration (read-only in the container) |
| `mosquitto/config/start.sh` | prepares the password and ACL files, starts the broker |
| `mqtt_auth` volume | `passwd` and `aclfile`; shared by the broker and `mqtt-consumer` (group gid 1883, mode 0640) |
| `mosquitto_data` volume | persisted sessions and QoS 1 queues |

To change the application password, update `MQTT_PASSWORD` in `.env` and run
`docker compose --profile iot up -d` (the broker and `mqtt-consumer` restart).
