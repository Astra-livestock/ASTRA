#!/bin/bash
# DR Drill — автоматическая проверка backup + restore (§9, TABLE 23)
# Запускать раз в неделю / перед релизом.
# Использование: ./scripts/dr_drill.sh
#
# Алгоритм:
# 1. Создаёт свежий pg_dump
# 2. Восстанавливает в временную БД
# 3. Проверяет целостность (счётчики таблиц)
# 4. Удаляет временную БД
# 5. Выводит результат PASS / FAIL

set -euo pipefail

DB_HOST="${DB_HOST:-db}"
DB_PORT="${DB_PORT:-5432}"
DB_USER="${DB_USER:-farmuser}"
DB_NAME="${DB_NAME:-farmdb}"
DR_DB_NAME="${DB_NAME}_dr_drill"
BACKUP_DIR="${BACKUP_DIR:-/backups}"
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
DUMP_FILE="${BACKUP_DIR}/dr_drill_${TIMESTAMP}.dump"

cleanup() {
  echo "=== Очистка ==="
  PGPASSWORD="${DB_PASSWORD}" dropdb \
    -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" \
    --if-exists "$DR_DB_NAME" 2>/dev/null || true
  rm -f "$DUMP_FILE" 2>/dev/null || true
}
trap cleanup EXIT

echo "================================================================"
echo "  DR DRILL — Disaster Recovery Verification"
echo "  $(date)"
echo "================================================================"
echo ""

# Шаг 1: Dump
echo "=== Шаг 1/4: Создание pg_dump ==="
mkdir -p "$BACKUP_DIR"
PGPASSWORD="${DB_PASSWORD}" pg_dump \
  -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" \
  -Fc -f "$DUMP_FILE" "$DB_NAME"
DUMP_SIZE=$(stat -f%z "$DUMP_FILE" 2>/dev/null || stat -c%s "$DUMP_FILE" 2>/dev/null)
echo "  Dump: $DUMP_FILE ($DUMP_SIZE bytes)"

# Шаг 2: Restore в временную БД
echo ""
echo "=== Шаг 2/4: Восстановление в '$DR_DB_NAME' ==="
PGPASSWORD="${DB_PASSWORD}" dropdb \
  -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" \
  --if-exists "$DR_DB_NAME"
PGPASSWORD="${DB_PASSWORD}" createdb \
  -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" "$DR_DB_NAME"
PGPASSWORD="${DB_PASSWORD}" pg_restore \
  -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" \
  -d "$DR_DB_NAME" --no-owner --no-privileges \
  "$DUMP_FILE"
echo "  Restore OK"

# Шаг 3: Сравнение счётчиков
echo ""
echo "=== Шаг 3/4: Проверка целостности ==="

get_counts() {
  local db=$1
  PGPASSWORD="${DB_PASSWORD}" psql \
    -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$db" \
    -t -A -c "
      SELECT
        (SELECT count(*) FROM accounts_tenant) ||','||
        (SELECT count(*) FROM accounts_user) ||','||
        (SELECT count(*) FROM core_animal) ||','||
        (SELECT count(*) FROM core_species) ||','||
        (SELECT count(*) FROM core_breed);
    "
}

ORIG_COUNTS=$(get_counts "$DB_NAME")
DR_COUNTS=$(get_counts "$DR_DB_NAME")

echo "  Оригинал:     $ORIG_COUNTS"
echo "  Восстановлено: $DR_COUNTS"

PASS=true
if [ "$ORIG_COUNTS" != "$DR_COUNTS" ]; then
  PASS=false
fi

# Шаг 4: WAL archive check
echo ""
echo "=== Шаг 4/4: Проверка WAL-архива ==="
WAL_DIR="/var/lib/postgresql/wal_archive"
if [ -d "$WAL_DIR" ]; then
  WAL_COUNT=$(find "$WAL_DIR" -name "0*" -type f 2>/dev/null | wc -l)
  LATEST_WAL=$(find "$WAL_DIR" -name "0*" -type f -printf '%T@ %p\n' 2>/dev/null | sort -n | tail -1 | awk '{print $2}')
  echo "  WAL-сегментов: $WAL_COUNT"
  echo "  Последний:     ${LATEST_WAL:-N/A}"
else
  echo "  WAL-директория не найдена (ожидаемо вне Docker)"
fi

# Результат
echo ""
echo "================================================================"
if [ "$PASS" = true ]; then
  echo "  РЕЗУЛЬТАТ: PASS"
  echo "  Backup + Restore работает корректно."
else
  echo "  РЕЗУЛЬТАТ: FAIL"
  echo "  Несовпадение данных! Проверьте конфигурацию."
fi
echo "  Дата: $(date)"
echo "================================================================"
