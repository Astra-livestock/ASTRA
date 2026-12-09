#!/bin/bash
# Обновление АСТРА до новой версии с автоматическим откатом.
#
#   bash scripts/deploy.sh            # обновить до текущего origin/main
#   bash scripts/deploy.sh v1.2.0     # до тега/коммита
#   bash scripts/deploy.sh v1.2.0 --force   # без проверки CI (осознанно!)
#
# Шаги:
#   0. проверка CI: ставится только коммит, для которого GitHub Actions
#      завершился успешно;
#   1. страховочный бэкап базы (до миграций новой версии);
#   2. git checkout нужной версии, сборка образа astra-app:<git-sha>;
#   3. перезапуск со сменой APP_VERSION;
#   4. приёмка: web healthy, затем manage.py release_check — база, Redis,
#      воркеры Celery (и S3/MQTT, если включены) и выполнение контрольного
#      задания фоновым исполнителем;
#   5. ошибка сборки, запуска или приёмки за 5 минут — откат на предыдущий
#      образ и код, и та же приёмка для прежней версии. Миграции, уже
#      применённые новой версией, откатываются восстановлением страховочного
#      бэкапа (команда с точным именем файла печатается) — решение за оператором.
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
WAIT_TRIES="${DEPLOY_WAIT_TRIES:-60}"   # попыток приёмки
WAIT_SEC="${DEPLOY_WAIT_SEC:-5}"        # пауза между попытками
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
  SAFETY=$(grep -oE '^BACKUP_PATH=.*' /tmp/astra-predeploy.txt | head -1 | cut -d= -f2- | tr -d '' || true)
else
  echo "  (стек не запущен — пропуск)"
  SAFETY=""
fi

# Приёмка запущенной версии: web healthy и release_check (службы + контрольное задание)
accept() {
  local status
  for _ in $(seq 1 "$WAIT_TRIES"); do
    status=$(docker inspect --format '{{.State.Health.Status}}' "$(docker compose ps -q web)" 2>/dev/null || echo starting)
    if [ "$status" = "healthy" ] && docker compose exec -T web python manage.py release_check --timeout 60; then
      return 0
    fi
    sleep "$WAIT_SEC"
  done
  return 1
}

rollback() {
  echo "!!! $1 — ОТКАТ на $PREV_VERSION ($PREV_COMMIT)"
  docker compose logs --tail 50 web celery-default 2>/dev/null || true
  git checkout --quiet --detach "$PREV_COMMIT"
  if APP_VERSION="$PREV_VERSION" docker compose up -d --remove-orphans && accept; then
    echo "  Прежняя версия $PREV_VERSION работает."
  else
    echo "  ВНИМАНИЕ: прежняя версия не прошла приёмку — нужна ручная проверка (docs/RUNBOOK.md, раздел 8)."
  fi
  if [ -n "$SAFETY" ]; then
    echo "Если новая версия успела применить миграции, верните базу:"
    echo "  docker compose exec web bash scripts/restore.sh $SAFETY"
  fi
  exit 1
}

echo "=== 2/4 Код и образ ==="
git checkout --quiet --detach "$TARGET_SHA"
NEW_VERSION=$(git rev-parse --short HEAD)
if ! APP_VERSION="$NEW_VERSION" docker compose build web nginx; then
  git checkout --quiet --detach "$PREV_COMMIT"
  echo "ОШИБКА: образ $NEW_VERSION не собран. Работающая версия $PREV_VERSION не менялась."
  exit 1
fi
echo "  версия: $PREV_VERSION -> $NEW_VERSION"

echo "=== 3/4 Перезапуск ==="
APP_VERSION="$NEW_VERSION" docker compose up -d --remove-orphans || rollback "docker compose up завершился ошибкой"

echo "=== 4/4 Приёмка (до $((WAIT_TRIES * WAIT_SEC)) с) ==="
accept || rollback "версия $NEW_VERSION не прошла приёмку"
echo "$NEW_VERSION" > "$STATE_FILE"
# Место на диске: оставляем текущий и предыдущий образ для отката
docker images astra-app --format '{{.Tag}}' | grep -vxE "$NEW_VERSION|$PREV_VERSION|latest"   | xargs -r -I{} docker rmi "astra-app:{}" >/dev/null 2>&1 || true
docker image prune -f >/dev/null
docker builder prune -f --filter "until=168h" >/dev/null 2>&1 || true
echo "=== Готово: работает версия $NEW_VERSION ==="
