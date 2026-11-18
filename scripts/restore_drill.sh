#!/bin/bash
# Учение по scripts/restore.sh на одноразовом PostgreSQL (контейнер удаляется).
#
# Сценарии:
#   1. страховочный бэкап не удался  -> база не изменена;
#   2. дамп без основных таблиц       -> база не изменена, временной базы нет;
#   3. исправный дамп                 -> данные из дампа, прежняя база сохранена.
#
#   bash scripts/restore_drill.sh
#
# Restore drill on a disposable PostgreSQL container: a failed safety backup
# and a bad dump leave the database untouched; a good dump replaces it and the
# previous database is kept for rollback.
set -euo pipefail
cd "$(dirname "$0")/.."

IMAGE=$(grep -oE 'postgres:[0-9]+-alpine@sha256:[0-9a-f]{64}' docker-compose.yml | head -1)
NAME="restore-drill-$$"
export MSYS_NO_PATHCONV=1

docker run -d --rm --name "$NAME" -e POSTGRES_USER=farmuser -e POSTGRES_PASSWORD=drill -e POSTGRES_DB=farmdb \
  -v "$(pwd)/scripts:/drill:ro" "$IMAGE" > /dev/null
trap 'docker rm -f "$NAME" > /dev/null 2>&1 || true' EXIT
for _ in $(seq 1 30); do
  docker exec "$NAME" pg_isready -U farmuser -d farmdb -h 127.0.0.1 > /dev/null 2>&1 && break
  sleep 1
done
sleep 2

run() { docker exec -e DB_HOST=127.0.0.1 -e DB_PASSWORD=drill -e PGPASSWORD=drill "$NAME" "$@"; }
sql() { run psql -U farmuser -h 127.0.0.1 -qtAX -v ON_ERROR_STOP=1 "$@"; }
animals() { sql -d farmdb -c "SELECT string_agg(name, ',' ORDER BY name) FROM core_animal"; }
fail() { echo "FAIL: $*"; exit 1; }

SCHEMA="CREATE TABLE django_migrations(id int); CREATE TABLE accounts_tenant(id int);
        CREATE TABLE accounts_user(id int); CREATE TABLE core_animal(name text);"
# база в дампе: одно животное «from_dump»
sql -d postgres -c "CREATE DATABASE src"
sql -d src -c "$SCHEMA INSERT INTO core_animal VALUES ('from_dump');"
run pg_dump -U farmuser -h 127.0.0.1 -Fc -f /tmp/good.dump src
# дамп без таблиц приложения
sql -d postgres -c "CREATE DATABASE junk"
sql -d junk -c "CREATE TABLE other(x int); INSERT INTO other VALUES (1);"
run pg_dump -U farmuser -h 127.0.0.1 -Fc -f /tmp/junk.dump junk
# рабочая база: животное «current»
sql -d farmdb -c "$SCHEMA INSERT INTO core_animal VALUES ('current');"
run mkdir -p /backups

echo "== 1. Страховочный бэкап не удался"
if run env BACKUP_DIR=/nonexistent bash /drill/restore.sh /tmp/good.dump --yes > /tmp/drill1.txt 2>&1; then
  cat /tmp/drill1.txt; fail "ожидался отказ"
fi
[ "$(animals)" = current ] || fail "база изменена"
grep -q "НЕ изменена" /tmp/drill1.txt || fail "нет сообщения об отказе"
echo "   PASS"

echo "== 2. Дамп без основных таблиц"
if run bash /drill/restore.sh /tmp/junk.dump --yes > /tmp/drill2.txt 2>&1; then
  cat /tmp/drill2.txt; fail "ожидался отказ"
fi
[ "$(animals)" = current ] || fail "база изменена"
[ -z "$(sql -d postgres -c "SELECT datname FROM pg_database WHERE datname LIKE 'farmdb_restore_%'")" ] \
  || fail "временная база не удалена"
echo "   PASS"

echo "== 3. Исправный дамп"
run bash /drill/restore.sh /tmp/good.dump --yes > /tmp/drill3.txt 2>&1 || { cat /tmp/drill3.txt; fail "восстановление"; }
[ "$(animals)" = from_dump ] || fail "данные не из дампа"
old=$(sql -d postgres -c "SELECT datname FROM pg_database WHERE datname LIKE 'farmdb_before_%'")
[ -n "$old" ] || fail "прежняя база не сохранена"
[ "$(sql -d "$old" -c "SELECT name FROM core_animal")" = current ] || fail "прежняя база повреждена"
run sh -c 'ls /backups/pre_restore_*.dump' > /dev/null || fail "нет страховочного бэкапа"
echo "   PASS"

echo "=== PASS: restore.sh обратим"
