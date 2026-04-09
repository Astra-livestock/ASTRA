#!/bin/bash
# Генерация самоподписанных TLS-сертификатов (§12.2)
# Использование: ./scripts/generate_certs.sh

set -e

CERT_DIR="nginx/certs"
mkdir -p "$CERT_DIR"

if [ -f "$CERT_DIR/server.crt" ] && [ -f "$CERT_DIR/server.key" ]; then
    echo "Сертификаты уже существуют. Для перегенерации удалите:"
    echo "  $CERT_DIR/server.crt"
    echo "  $CERT_DIR/server.key"
    exit 0
fi

echo "=== Генерация самоподписанного TLS-сертификата ==="
openssl req -x509 -nodes -days 365 \
    -newkey rsa:2048 \
    -keyout "$CERT_DIR/server.key" \
    -out "$CERT_DIR/server.crt" \
    -subj "/C=RU/ST=Orenburg/L=Orenburg/O=FarmIQ/CN=farm.local"

echo "=== Сертификат создан ==="
echo "  $CERT_DIR/server.crt"
echo "  $CERT_DIR/server.key"
