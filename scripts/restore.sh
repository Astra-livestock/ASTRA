#!/bin/bash
# Восстановление из pg_dump backup (§9, TABLE 23)
# Использование: ./scripts/restore.sh <path_to_dump>
# Пример:       ./scripts/restore.sh /backups/farmdb_20260409_020000.dump

set -euo pipefail

if [ -z "${1:-}" ]; then
  echo "Использование: $0 <path_to_dump>"
  echo "Пример:        $0 /backups/farmdb_20260409_020000.dump"
  exit 1
fi

DUMP_FILE="$1"

if [ ! -f "$DUMP_FILE" ]; then
  echo "ОШИБКА: файл не найден: $DUMP_FILE"
  exit 1
fi

DB_HOST="${DB_HOST:-db}"
DB_PORT="${DB_PORT:-5432}"
DB_USER="${DB_USER:-farmuser}"
DB_NAME="${DB_NAME:-farmdb}"

echo "=== ВНИМАНИЕ: Это перезапишет базу данных '$DB_NAME' ==="
echo "Файл: $DUMP_FILE"
echo "Хост:  $DB_HOST:$DB_PORT"
echo ""
read -p "Продолжить? (y/N): " confirm
if [ "$confirm" != "y" ] && [ "$confirm" != "Y" ]; then
  echo "Отменено."
  exit 0
fi

echo ""
echo "=== Шаг 1: Завершение активных соединений ==="
PGPASSWORD="${DB_PASSWORD}" psql \
  -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d postgres \
  -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$DB_NAME' AND pid <> pg_backend_pid();" \
  2>/dev/null || true

echo "=== Шаг 2: Пересоздание БД ==="
PGPASSWORD="${DB_PASSWORD}" dropdb \
  -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" \
  --if-exists "$DB_NAME"

PGPASSWORD="${DB_PASSWORD}" createdb \
  -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" \
  "$DB_NAME"

echo "=== Шаг 3: Восстановление из дампа ==="
PGPASSWORD="${DB_PASSWORD}" pg_restore \
  -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" \
  -d "$DB_NAME" \
  --no-owner --no-privileges \
  --jobs=2 \
  "$DUMP_FILE"

echo ""
echo "=== Восстановление завершено ==="
echo "БД '$DB_NAME' восстановлена из: $DUMP_FILE"

# Проверка целостности
echo ""
echo "=== Шаг 4: Проверка ==="
PGPASSWORD="${DB_PASSWORD}" psql \
  -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" \
  -c "SELECT
        (SELECT count(*) FROM core_animal) AS animals,
        (SELECT count(*) FROM accounts_tenant) AS tenants,
        (SELECT count(*) FROM accounts_user) AS users;"

echo "=== Готово ==="
