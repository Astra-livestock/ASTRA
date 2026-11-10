#!/bin/bash
# Обновление АСТРА до новой версии с автоматическим откатом (.full-review OPS-H1).
#
#   bash scripts/deploy.sh            # обновить до текущего origin/main
#   bash scripts/deploy.sh v1.2.0     # до тега/коммита
#
# Шаги:
#   1. страховочный бэкап базы (до миграций новой версии);
#   2. git checkout нужной версии, сборка образа astra-app:<git-sha>;
#   3. перезапуск со сменой APP_VERSION, ожидание healthcheck web;
#   4. если web не стал healthy за 5 минут — откат на предыдущий образ и код.
#      Миграции, уже применённые новой версией, откатываются восстановлением
#      страховочного бэкапа (команда печатается) — решение за оператором.
set -euo pipefail
cd "$(dirname "$0")/.."

TARGET="${1:-origin/main}"
STATE_FILE=".deploy-state"
PREV_VERSION="latest"
[ -f "$STATE_FILE" ] && PREV_VERSION=$(cat "$STATE_FILE")
PREV_COMMIT=$(git rev-parse HEAD)

echo "=== 1/4 Страховочный бэкап ==="
if docker compose ps --status running --services 2>/dev/null | grep -qx web; then
  docker compose exec -T web python manage.py backup_now --no-media | tee /tmp/astra-predeploy.txt
  SAFETY=$(grep -oE '/backups/farmdb_[0-9_]+\.dump' /tmp/astra-predeploy.txt | head -1 || true)
else
  echo "  (стек не запущен — пропуск)"
  SAFETY=""
fi

echo "=== 2/4 Код и образ ==="
git fetch --quiet origin
git checkout --quiet --detach "$TARGET"
NEW_VERSION=$(git rev-parse --short HEAD)
APP_VERSION="$NEW_VERSION" docker compose build web
echo "  версия: $PREV_VERSION -> $NEW_VERSION"

echo "=== 3/4 Перезапуск ==="
APP_VERSION="$NEW_VERSION" docker compose up -d --remove-orphans

echo "=== 4/4 Проверка (до 5 минут) ==="
for _ in $(seq 1 60); do
  STATUS=$(docker inspect --format '{{.State.Health.Status}}' "$(docker compose ps -q web)" 2>/dev/null || echo starting)
  if [ "$STATUS" = "healthy" ]; then
    echo "$NEW_VERSION" > "$STATE_FILE"
    echo "=== Готово: работает версия $NEW_VERSION ==="
    exit 0
  fi
  sleep 5
done

echo "!!! web не стал healthy — ОТКАТ на $PREV_VERSION ($PREV_COMMIT)"
docker compose logs --tail 50 web || true
git checkout --quiet --detach "$PREV_COMMIT"
APP_VERSION="$PREV_VERSION" docker compose up -d --remove-orphans
if [ -n "$SAFETY" ]; then
  echo "Если новая версия успела применить миграции, верните базу:"
  echo "  docker compose exec web bash scripts/restore.sh $SAFETY"
fi
exit 1
