#!/bin/bash
# Ручной бекап БД (§9)
# Использование: ./scripts/backup.sh

set -e

BACKUP_DIR="${BACKUP_DIR:-/backups}"
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
FILENAME="farmdb_${TIMESTAMP}.dump"
FILEPATH="${BACKUP_DIR}/${FILENAME}"

mkdir -p "$BACKUP_DIR"

echo "=== Creating backup: ${FILEPATH} ==="
PGPASSWORD="${DB_PASSWORD}" pg_dump \
    -h "${DB_HOST:-db}" \
    -p "${DB_PORT:-5432}" \
    -U "${DB_USER:-farmuser}" \
    -Fc \
    -f "$FILEPATH" \
    "${DB_NAME:-farmdb}"

SIZE=$(stat -f%z "$FILEPATH" 2>/dev/null || stat -c%s "$FILEPATH" 2>/dev/null)
echo "=== Backup complete: ${FILEPATH} (${SIZE} bytes) ==="

# Удалить бекапы старше 7 дней
find "$BACKUP_DIR" -name "farmdb_*.dump" -mtime +7 -delete
echo "=== Old backups cleaned ==="
