#!/bin/sh
# Самоподписанный TLS-сертификат для nginx (§12.2).
#
# В Docker вызывается автоматически сервисом `certs` при `docker compose up`
# (только если сертификата ещё нет). Вручную:  sh scripts/generate_certs.sh
#
# Свой сертификат (например, Let's Encrypt): положите server.crt и server.key
# в nginx/certs/ — существующие файлы скрипт не трогает.
#
# Дополнительные имена в сертификате: CERT_EXTRA_SAN="DNS:farm.local,IP:192.168.1.10"

set -e

CERT_DIR="${CERT_DIR:-nginx/certs}"
mkdir -p "$CERT_DIR"

if [ -s "$CERT_DIR/server.crt" ] && [ -s "$CERT_DIR/server.key" ]; then
    echo "TLS: сертификат уже есть ($CERT_DIR/server.crt) — пропуск."
    exit 0
fi

SAN="DNS:localhost,IP:127.0.0.1"
if [ -n "${CERT_EXTRA_SAN:-}" ]; then
    SAN="$SAN,$CERT_EXTRA_SAN"
fi

echo "=== TLS: генерация самоподписанного сертификата ($SAN) ==="
openssl req -x509 -nodes -days 825 \
    -newkey rsa:2048 \
    -keyout "$CERT_DIR/server.key" \
    -out "$CERT_DIR/server.crt" \
    -subj "/C=RU/O=ASTRA/CN=localhost" \
    -addext "subjectAltName=$SAN"
chmod 644 "$CERT_DIR/server.crt"
chmod 600 "$CERT_DIR/server.key"

echo "=== TLS: готово — $CERT_DIR/server.crt, $CERT_DIR/server.key ==="
