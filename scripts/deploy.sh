#!/bin/bash
# Обновление АСТРА до новой версии с автоматическим откатом (.full-review OPS-H1).
#
#   bash scripts/deploy.sh            # обновить до текущего origin/main
#   bash scripts/deploy.sh v1.2.0     # до тега/коммита
#   bash scripts/deploy.sh v1.2.0 --force   # без проверки CI (осознанно!)
#
# Шаги:
#   0. проверка CI: ставится только коммит, для которого GitHub Actions
#      завершился успешно (.full-review OPS-H2; нужен `gh auth login`);
#   1. страховочный бэкап базы (до миграций новой версии);
#   2. git checkout нужной версии, сборка образа astra-app:<git-sha>;
#   3. перезапуск со сменой APP_VERSION, ожидание healthcheck web;
#   4. если web не стал healthy за 5 минут — откат на предыдущий образ и код.
#      Миграции, уже применённые новой версией, откатываются восстановлением
#      страховочного бэкапа (команда печатается) — решение за оператором.
set -euo pipefail
cd "$(dirname "$0")/.."

TARGET="origin/main"
FORCE=false
for arg in "$@"; do
  case "$arg" in
    --force) FORCE=true ;;
    -*) echo "Неизвестный параметр: $arg"; exit 1 ;;
    *) TARGET="$arg" ;;
  esac
done
STATE_FILE=".deploy-state"
PREV_VERSION="latest"
[ -f "$STATE_FILE" ] && PREV_VERSION=$(cat "$STATE_FILE")
PREV_COMMIT=$(git rev-parse HEAD)

echo "=== 0/4 Проверка CI для $TARGET ==="
git fetch --quiet --tags origin
TARGET_SHA=$(git rev-parse "$TARGET^{commit}")
if [ "$FORCE" = true ]; then
  echo "  --force: проверка CI пропущена для ${TARGET_SHA:0:7}"
elif ! command -v gh >/dev/null || ! gh auth status >/dev/null 2>&1; then
  echo "ОШИБКА: нужен GitHub CLI с входом (gh auth login), чтобы проверить CI коммита ${TARGET_SHA:0:7}."
  echo "        Без проверки: bash scripts/deploy.sh $TARGET --force"
  exit 1
else
  CI=$(gh run list --workflow ci.yml --commit "$TARGET_SHA" --limit 1 \
         --json status,conclusion -q '.[0] | "\(.status) \(.conclusion)"' 2>/dev/null || true)
  if [ "$CI" != "completed success" ]; then
    echo "ОШИБКА: CI для ${TARGET_SHA:0:7} не зелёный (${CI:-прогона нет}). Обновление отменено."
    echo "        Дождитесь CI или проверьте: gh run list --commit $TARGET_SHA"
    exit 1
  fi
  echo "  CI успешен для ${TARGET_SHA:0:7}"
fi

echo "=== 1/4 Страховочный бэкап ==="
if docker compose ps --status running --services 2>/dev/null | grep -qx web; then
  docker compose exec -T web python manage.py backup_now --no-media | tee /tmp/astra-predeploy.txt
  SAFETY=$(grep -oE '/backups/farmdb_[0-9_]+\.dump' /tmp/astra-predeploy.txt | head -1 || true)
else
  echo "  (стек не запущен — пропуск)"
  SAFETY=""
fi

echo "=== 2/4 Код и образ ==="
git checkout --quiet --detach "$TARGET_SHA"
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
    # Место на диске (OPS-L4): оставляем текущий и предыдущий образ для отката
    docker images astra-app --format '{{.Tag}}' | grep -vxE "$NEW_VERSION|$PREV_VERSION|latest" \
      | xargs -r -I{} docker rmi "astra-app:{}" >/dev/null 2>&1 || true
    docker image prune -f >/dev/null
    docker builder prune -f --filter "until=168h" >/dev/null 2>&1 || true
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
