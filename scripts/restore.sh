#!/bin/bash
# Восстановление базы из pg_dump-бэкапа (§9).
#
#   docker compose exec web bash scripts/restore.sh /backups/farmdb_YYYYMMDD_HHMMSS.dump
#   docker compose exec web bash scripts/restore.sh /backups/farmdb_....dump --yes   # без вопроса
#   ... --with-media /backups/media_YYYYMMDD_HHMMSS.tar.gz                           # + файлы
#
# Порядок безопасен: дамп ПРОВЕРЯЕТСЯ до того, как текущая база будет
# удалена. Перед удалением автоматически делается страховочный бэкап.
# После восстановления перезапустите приложение: docker compose restart web celery-default celery-beat

set -euo pipefail

usage() {
  echo "Использование: $0 <файл.dump> [--yes] [--with-media <media_*.tar.gz>]"
  exit 1
}

DUMP_FILE="${1:-}"
[ -n "$DUMP_FILE" ] || usage
shift
ASSUME_YES=false
MEDIA_ARCHIVE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --yes|-y) ASSUME_YES=true ;;
    --with-media) shift; MEDIA_ARCHIVE="${1:-}"; [ -n "$MEDIA_ARCHIVE" ] || usage ;;
    *) usage ;;
  esac
  shift
done

# Секреты из файлов (Docker secrets): DB_PASSWORD_FILE, BACKUP_PASSPHRASE_FILE
for _v in DB_PASSWORD BACKUP_PASSPHRASE; do
  _f="${_v}_FILE"
  if [ -z "${!_v:-}" ] && [ -n "${!_f:-}" ] && [ -f "${!_f}" ]; then export "$_v=$(cat "${!_f}")"; fi
done
DB_HOST="${DB_HOST:-db}"
DB_PORT="${DB_PORT:-5432}"
DB_USER="${DB_USER:-farmuser}"
DB_NAME="${DB_NAME:-farmdb}"
export PGPASSWORD="${DB_PASSWORD:?DB_PASSWORD не задан}"

# Зашифрованный бэкап (*.enc, BACKUP_PASSPHRASE) — расшифровываем во временный файл
if [[ "$DUMP_FILE" == *.enc ]]; then
  : "${BACKUP_PASSPHRASE:?Бэкап зашифрован: задайте BACKUP_PASSPHRASE}"
  PLAIN="/tmp/restore_$(date +%s).dump"
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:BACKUP_PASSPHRASE -in "$DUMP_FILE" -out "$PLAIN" \
    || { echo "ОШИБКА: не удалось расшифровать (неверный пароль?). База данных НЕ изменена."; exit 1; }
  trap 'rm -f "$PLAIN"' EXIT
  DUMP_FILE="$PLAIN"
fi
if [ -n "$MEDIA_ARCHIVE" ] && [[ "$MEDIA_ARCHIVE" == *.enc ]]; then
  PLAIN_MEDIA="/tmp/restore_media_$(date +%s).tar.gz"
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:BACKUP_PASSPHRASE -in "$MEDIA_ARCHIVE" -out "$PLAIN_MEDIA" \
    || { echo "ОШИБКА: не удалось расшифровать архив файлов."; exit 1; }
  MEDIA_ARCHIVE="$PLAIN_MEDIA"
fi

echo "=== Шаг 1/5: Проверка дампа ==="
if [ ! -s "$DUMP_FILE" ]; then
  echo "ОШИБКА: файл не найден или пуст: $DUMP_FILE"
  exit 1
fi
if ! pg_restore --list "$DUMP_FILE" > /tmp/restore_toc.txt 2>/tmp/restore_err.txt \
   || ! grep -q "TABLE DATA" /tmp/restore_toc.txt; then
  echo "ОШИБКА: дамп повреждён или не является бэкапом pg_dump -Fc:"
  cat /tmp/restore_err.txt
  echo "База данных НЕ изменена."
  exit 1
fi
echo "  Дамп корректен ($(grep -c 'TABLE DATA' /tmp/restore_toc.txt) таблиц с данными)."
if [ -n "$MEDIA_ARCHIVE" ] && ! tar -tzf "$MEDIA_ARCHIVE" > /dev/null 2>&1; then
  echo "ОШИБКА: архив файлов повреждён: $MEDIA_ARCHIVE. База данных НЕ изменена."
  exit 1
fi

echo ""
echo "=== ВНИМАНИЕ: база '$DB_NAME' на $DB_HOST:$DB_PORT будет ЗАМЕНЕНА содержимым $DUMP_FILE ==="
if [ "$ASSUME_YES" != true ]; then
  read -r -p "Продолжить? (y/N): " confirm
  if [ "$confirm" != "y" ] && [ "$confirm" != "Y" ]; then
    echo "Отменено. База данных не изменена."
    exit 0
  fi
fi

echo "=== Шаг 2/5: Страховочный бэкап текущей базы ==="
SAFETY="${BACKUP_DIR:-/backups}/pre_restore_$(date +%Y%m%d_%H%M%S).dump"
if pg_dump -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -Fc -f "$SAFETY" "$DB_NAME" 2>/dev/null; then
  echo "  Сохранено: $SAFETY"
else
  echo "  (текущая база недоступна или пуста — страховочный бэкап пропущен)"
  rm -f "$SAFETY"
fi

echo "=== Шаг 3/5: Пересоздание БД ==="
psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d postgres -q \
  -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$DB_NAME' AND pid <> pg_backend_pid();" \
  > /dev/null
dropdb -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" --if-exists "$DB_NAME"
createdb -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" "$DB_NAME"

echo "=== Шаг 4/5: Восстановление ==="
pg_restore -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" \
  --no-owner --no-privileges --exit-on-error "$DUMP_FILE"
if [ -n "$MEDIA_ARCHIVE" ]; then
  MEDIA_PARENT="$(dirname "${MEDIA_ROOT:-/app/media}")"
  tar -xzf "$MEDIA_ARCHIVE" -C "$MEDIA_PARENT"
  echo "  Файлы восстановлены из $MEDIA_ARCHIVE"
fi

echo "=== Шаг 5/5: Проверка ==="
psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -c "SELECT
      (SELECT count(*) FROM accounts_tenant) AS tenants,
      (SELECT count(*) FROM accounts_user)   AS users,
      (SELECT count(*) FROM core_animal)     AS animals;"

echo "=== Готово. Перезапустите приложение: docker compose restart web celery-default celery-beat ==="
