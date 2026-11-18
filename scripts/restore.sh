#!/bin/bash
# Восстановление базы из pg_dump-бэкапа.
#
#   docker compose exec web bash scripts/restore.sh /backups/farmdb_YYYYMMDD_HHMMSS.dump
#   docker compose exec web bash scripts/restore.sh /backups/farmdb_....dump --yes   # без вопроса
#   ... --with-media /backups/media_YYYYMMDD_HHMMSS.tar.gz                           # + файлы
#
# Порядок обратим: дамп проверяется и восстанавливается в ОТДЕЛЬНУЮ базу;
# текущая база не меняется, пока новая не восстановлена и не проверена.
# Затем базы меняются именами, прежняя остаётся как <имя>_before_<время>
# для отката. Если страховочный бэкап текущей базы не удался, замена не
# выполняется. После восстановления перезапустите приложение:
#   docker compose restart web celery-default celery-beat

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

psql_q() { psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d postgres -qtAX -v ON_ERROR_STOP=1 -c "$1"; }
db_exists() { [ "$(psql_q "SELECT 1 FROM pg_database WHERE datname = '$1'")" = 1 ]; }
STAMP="$(date +%Y%m%d_%H%M%S)"
NEW_DB="${DB_NAME}_restore_${STAMP}"
OLD_DB="${DB_NAME}_before_${STAMP}"
cleanup_new_db() {
  dropdb -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" --if-exists "$NEW_DB" 2>/dev/null || true
}

echo "=== Шаг 1/6: Проверка дампа ==="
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
echo "    (прежняя база сохранится как '$OLD_DB')"
if [ "$ASSUME_YES" != true ]; then
  read -r -p "Продолжить? (y/N): " confirm
  if [ "$confirm" != "y" ] && [ "$confirm" != "Y" ]; then
    echo "Отменено. База данных не изменена."
    exit 0
  fi
fi

echo "=== Шаг 2/6: Страховочный бэкап текущей базы ==="
SAFETY=""
if db_exists "$DB_NAME"; then
  SAFETY="${BACKUP_DIR:-/backups}/pre_restore_${STAMP}.dump"
  if ! pg_dump -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -Fc -f "$SAFETY" "$DB_NAME"; then
    rm -f "$SAFETY"
    echo "ОШИБКА: страховочный бэкап не создан (место на диске, права?). База данных НЕ изменена."
    exit 1
  fi
  echo "  Сохранено: $SAFETY"
else
  echo "  Базы '$DB_NAME' нет — страховочный бэкап не нужен."
fi

echo "=== Шаг 3/6: Восстановление в отдельную базу $NEW_DB ==="
createdb -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" "$NEW_DB"
if ! pg_restore -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$NEW_DB" \
     --no-owner --no-privileges --exit-on-error "$DUMP_FILE"; then
  cleanup_new_db
  echo "ОШИБКА: восстановление не удалось (дамп повреждён внутри или не хватает места)."
  echo "Текущая база '$DB_NAME' НЕ изменена."
  exit 1
fi

echo "=== Шаг 4/6: Проверка восстановленной базы ==="
if ! CHECK=$(psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$NEW_DB" -qtAX -v ON_ERROR_STOP=1 -c "SELECT
      (SELECT count(*) FROM django_migrations) || ' migrations, ' ||
      (SELECT count(*) FROM accounts_tenant)   || ' tenants, ' ||
      (SELECT count(*) FROM accounts_user)     || ' users, ' ||
      (SELECT count(*) FROM core_animal)       || ' animals'"); then
  cleanup_new_db
  echo "ОШИБКА: в восстановленной базе нет основных таблиц. Текущая база '$DB_NAME' НЕ изменена."
  exit 1
fi
echo "  $CHECK"

echo "=== Шаг 5/6: Замена базы ==="
# Новые подключения к текущей базе запрещаются, открытые закрываются; затем
# базы меняются именами. Прежняя база остаётся для отката.
if db_exists "$DB_NAME"; then
  psql_q "ALTER DATABASE \"$DB_NAME\" ALLOW_CONNECTIONS false" > /dev/null
  psql_q "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$DB_NAME' AND pid <> pg_backend_pid()" > /dev/null
  if ! psql_q "ALTER DATABASE \"$DB_NAME\" RENAME TO \"$OLD_DB\"" > /dev/null; then
    psql_q "ALTER DATABASE \"$DB_NAME\" ALLOW_CONNECTIONS true" > /dev/null
    cleanup_new_db
    echo "ОШИБКА: не удалось переименовать текущую базу. Она НЕ изменена."
    exit 1
  fi
  psql_q "ALTER DATABASE \"$OLD_DB\" ALLOW_CONNECTIONS true" > /dev/null
fi
psql_q "ALTER DATABASE \"$NEW_DB\" RENAME TO \"$DB_NAME\"" > /dev/null
echo "  База '$DB_NAME' заменена; прежняя сохранена как '$OLD_DB'."

echo "=== Шаг 6/6: Файлы ==="
if [ -n "$MEDIA_ARCHIVE" ]; then
  MEDIA_DIR="${MEDIA_ROOT:-/app/media}"
  MEDIA_SAFETY="${BACKUP_DIR:-/backups}/pre_restore_media_${STAMP}.tar.gz"
  if [ -d "$MEDIA_DIR" ] && ! tar -czf "$MEDIA_SAFETY" -C "$(dirname "$MEDIA_DIR")" "$(basename "$MEDIA_DIR")"; then
    rm -f "$MEDIA_SAFETY"
    echo "ОШИБКА: страховочная копия файлов не создана; файлы не восстановлены."
    echo "База уже восстановлена. Повторите с --with-media после освобождения места."
    exit 1
  fi
  tar -xzf "$MEDIA_ARCHIVE" -C "$(dirname "$MEDIA_DIR")"
  echo "  Файлы восстановлены из $MEDIA_ARCHIVE (прежние: $MEDIA_SAFETY)"
else
  echo "  Архив файлов не указан — пропущено."
fi

echo ""
echo "=== Готово. Перезапустите приложение: docker compose restart web celery-default celery-beat ==="
if db_exists "$OLD_DB"; then
  echo "Откат на прежнюю базу (если понадобится), после остановки приложения:"
  echo "  psql -U $DB_USER -d postgres -c 'ALTER DATABASE \"$DB_NAME\" RENAME TO \"${DB_NAME}_failed_${STAMP}\"' \\"
  echo "       -c 'ALTER DATABASE \"$OLD_DB\" RENAME TO \"$DB_NAME\"'"
  echo "Когда новая база проверена, прежнюю можно удалить: dropdb -U $DB_USER $OLD_DB"
fi
