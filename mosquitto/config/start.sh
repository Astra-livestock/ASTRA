#!/bin/sh
# Запуск брокера: подготовить файлы паролей и ACL в томе mqtt_auth, затем mosquitto.
#
# Том общий с mqtt-consumer (образ приложения): там команда mosquitto_provision
# дописывает учётные записи устройств. Доступ через общую группу gid 1883
# (в образе приложения пользователь django в неё входит), права 0640.
set -eu
umask 027

AUTH=/mosquitto/auth
: "${MQTT_USERNAME:?MQTT_USERNAME не задан}"
: "${MQTT_PASSWORD:?MQTT_PASSWORD не задан}"

mkdir -p "$AUTH"
chown mosquitto:mosquitto "$AUTH"
chmod 2770 "$AUTH"
[ -f "$AUTH/passwd" ] || : > "$AUTH/passwd"
[ -f "$AUTH/aclfile" ] || : > "$AUTH/aclfile"

# Учётная запись приложения: пароль из окружения (смена пароля — перезапуск брокера)
mosquitto_passwd -b "$AUTH/passwd" "$MQTT_USERNAME" "$MQTT_PASSWORD"

if ! grep -q "^user $MQTT_USERNAME\$" "$AUTH/aclfile"; then
    {
        printf '# === приложение АСТРА (создано start.sh) ===\n'
        printf 'user %s\n' "$MQTT_USERNAME"
        printf 'topic read farm/+/devices/+/telemetry/+\n'
        printf 'topic read farm/+/devices/+/state\n'
        printf 'topic write farm/+/commands/+\n\n'
        cat "$AUTH/aclfile"
    } > "$AUTH/aclfile.new"
    mv "$AUTH/aclfile.new" "$AUTH/aclfile"
fi

chown mosquitto:mosquitto "$AUTH/passwd" "$AUTH/aclfile"
chmod 0640 "$AUTH/passwd" "$AUTH/aclfile"

exec mosquitto -c /mosquitto/config/mosquitto.conf
