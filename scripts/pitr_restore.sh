#!/bin/bash
# Восстановление PostgreSQL на момент времени (PITR) из еженедельной базовой
# копии (/backups/base_*) и WAL-архива (том pg_wal_archive). Запускать на ХОСТЕ
# в папке проекта (нужен docker). Процедура и когда её применять: docs/RUNBOOK.md.
#
#   bash scripts/pitr_restore.sh base_20261111_031828 --verify
#       проверка: восстановить во временный том, показать данные, всё удалить
#       (рабочая база не затрагивается) — делайте раз в месяц, как dr_drill.sh
#
#   bash scripts/pitr_restore.sh base_20261111_031828 --target-time "2026-11-12 14:30:00+03"
#       восстановить РАБОЧУЮ базу на указанный момент (без --target-time —
#       на последний доступный момент). Перед заменой текущие данные копируются
#       в том <проект>_pg_data_pre_pitr_<время>.
#
# Коды выхода: 0 — успех, 1 — ошибка (рабочая база не изменена, если сбой до шага 4).
set -euo pipefail
cd "$(dirname "$0")/.."

BASE="${1:-}"
[ -n "$BASE" ] || { sed -n '2,15p' "$0"; exit 1; }
shift
MODE=restore
TARGET_TIME=""
ASSUME_YES=false
while [ $# -gt 0 ]; do
  case "$1" in
    --verify) MODE=verify ;;
    --target-time) shift; TARGET_TIME="${1:?укажите время, например \"2026-11-12 14:30:00+03\"}" ;;
    --yes|-y) ASSUME_YES=true ;;
    *) echo "Неизвестный параметр: $1"; exit 1 ;;
  esac
  shift
done

export MSYS_NO_PATHCONV=1  # Git Bash на Windows не должен переписывать пути контейнера
DB_CID=$(docker compose ps -aq db)
[ -n "$DB_CID" ] || { echo "Контейнер db не найден: запустите стек (docker compose up -d)"; exit 1; }
PROJECT=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$DB_CID")
IMAGE=$(docker inspect -f '{{.Config.Image}}' "$DB_CID")
DB_USER=$(docker compose exec -T db printenv POSTGRES_USER | tr -d '\r')
DB_NAME=$(docker compose exec -T db printenv POSTGRES_DB | tr -d '\r')
STAGING="${PROJECT}_pitr_staging"
WAL_VOL="${PROJECT}_pg_wal_archive"
DATA_VOL="${PROJECT}_pg_data"
RECOVERY_OPTS="restore_command = 'gunzip -c /var/lib/postgresql/wal_archive/%f.gz > %p'
recovery_target_action = 'promote'"
[ -n "$TARGET_TIME" ] && RECOVERY_OPTS="$RECOVERY_OPTS
recovery_target_time = '$TARGET_TIME'"

cleanup() { docker rm -f astra-pitr-verify >/dev/null 2>&1 || true; docker volume rm -f "$STAGING" >/dev/null 2>&1 || true; }
trap cleanup EXIT

echo "=== Шаг 1: проверка базовой копии $BASE ==="
FILE=$(docker compose exec -T web sh -c "ls /backups/$BASE/base.tar.gz /backups/$BASE/base.tar.gz.enc 2>/dev/null | head -1" | tr -d '\r')
[ -n "$FILE" ] || { echo "ОШИБКА: нет /backups/$BASE/base.tar.gz(.enc). Список: docker compose exec web ls /backups"; exit 1; }
echo "  $FILE, начальный WAL: $(docker compose exec -T web cat "/backups/$BASE/START_WAL" | tr -d '\r')"

echo "=== Шаг 2: распаковка во временный том $STAGING ==="
cleanup
docker volume create "$STAGING" >/dev/null
if [[ "$FILE" == *.enc ]]; then
  READ="openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:BACKUP_PASSPHRASE -in $FILE"
else
  READ="cat $FILE"
fi
docker compose exec -T web sh -c "$READ" \
  | docker run --rm -i -u 0 -v "$STAGING:/data" --entrypoint sh "$IMAGE" -c \
      'tar -xzf - -C /data && mkdir -p /data/pg_wal && chown -R postgres:postgres /data && chmod 700 /data'
docker run --rm -u 0 -v "$STAGING:/data" --entrypoint sh "$IMAGE" -c \
  "touch /data/recovery.signal && printf '%s\n' \"$RECOVERY_OPTS\" >> /data/postgresql.auto.conf && chown postgres:postgres /data/recovery.signal"

wait_recovery() {  # $1 — команда psql; ждём окончания восстановления (до 30 мин)
  for _ in $(seq 1 900); do
    state=$($1 -tAc "SELECT pg_is_in_recovery()" 2>/dev/null | tr -d '\r' || true)
    [ "$state" = "f" ] && return 0
    sleep 2
  done
  return 1
}
COUNTS="SELECT (SELECT count(*) FROM accounts_tenant) AS tenants, (SELECT count(*) FROM core_animal) AS animals,
        (SELECT max(updated_at) FROM core_animal) AS last_change, now() AS now"

if [ "$MODE" = verify ]; then
  echo "=== Шаг 3: временный PostgreSQL воспроизводит WAL ==="
  docker run -d --name astra-pitr-verify -v "$STAGING:/var/lib/postgresql/data" \
    -v "$WAL_VOL:/var/lib/postgresql/wal_archive:ro" "$IMAGE" \
    postgres -c archive_mode=off -c listen_addresses='' >/dev/null
  if ! wait_recovery "docker exec astra-pitr-verify psql -U $DB_USER -d $DB_NAME"; then
    echo "ОШИБКА: восстановление не завершилось. Журнал:"; docker logs --tail 40 astra-pitr-verify; exit 1
  fi
  docker logs astra-pitr-verify 2>&1 | grep -E "redo done|recovery stopping|archive recovery complete" || true
  docker exec astra-pitr-verify psql -U "$DB_USER" -d "$DB_NAME" -c "$COUNTS"
  echo "=== PASS: базовая копия и WAL-архив пригодны для восстановления (рабочая база не изменялась) ==="
  exit 0
fi

echo ""
echo "=== ВНИМАНИЕ: рабочая база будет заменена состоянием на ${TARGET_TIME:-последний доступный момент} ==="
if [ "$ASSUME_YES" != true ]; then
  read -r -p "Продолжить? (y/N): " confirm
  [ "$confirm" = "y" ] || [ "$confirm" = "Y" ] || { echo "Отменено. База не изменена."; exit 0; }
fi

echo "=== Шаг 3: остановка приложения и базы ==="
docker compose stop
SAFETY="${PROJECT}_pg_data_pre_pitr_$(date +%Y%m%d_%H%M%S)"
docker volume create "$SAFETY" >/dev/null
docker run --rm -u 0 -v "$DATA_VOL:/from:ro" -v "$SAFETY:/to" --entrypoint sh "$IMAGE" -c 'cp -a /from/. /to/'
echo "  Текущие данные сохранены в томе $SAFETY (удалите вручную, когда убедитесь в результате)"

echo "=== Шаг 4: замена данных базовой копией (+ ещё не заархивированный WAL) ==="
docker run --rm -u 0 -v "$DATA_VOL:/data" -v "$STAGING:/staging:ro" -v "$SAFETY:/old:ro" --entrypoint sh "$IMAGE" -c \
  'find /data -mindepth 1 -delete && cp -a /staging/. /data/ \
   && find /old/pg_wal -maxdepth 1 -type f -name "0*" -exec cp -a {} /data/pg_wal/ \; ; chown -R postgres:postgres /data'

echo "=== Шаг 5: запуск базы и воспроизведение WAL ==="
docker compose up -d db
if ! wait_recovery "docker compose exec -T db psql -U $DB_USER -d $DB_NAME"; then
  echo "ОШИБКА: восстановление не завершилось: docker compose logs db. Прежние данные — в томе $SAFETY."; exit 1
fi
docker compose exec -T db psql -U "$DB_USER" -d "$DB_NAME" -q \
  -c "ALTER SYSTEM RESET restore_command" -c "ALTER SYSTEM RESET recovery_target_action" \
  -c "ALTER SYSTEM RESET recovery_target_time" -c "SELECT pg_reload_conf()" >/dev/null
docker compose exec -T db psql -U "$DB_USER" -d "$DB_NAME" -c "$COUNTS"

echo "=== Шаг 6: запуск приложения ==="
docker compose up -d
echo "=== Готово. Сразу сделайте новую базовую копию (новая линия времени): ==="
echo "    docker compose exec web python manage.py shell -c \"from apps.monitoring.tasks import weekly_base_backup; weekly_base_backup()\""
