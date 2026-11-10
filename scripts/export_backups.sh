#!/bin/bash
# Копирование бэкапов С СЕРВЕРА на внешний носитель / другой диск (запускать
# на хосте, в папке проекта). Бэкапы внутри Docker-тома лежат на том же диске,
# что и база: при отказе диска пропадут оба (.full-review OPS-C1).
#
#   bash scripts/export_backups.sh /mnt/usb/astra-backups        # Linux
#   bash scripts/export_backups.sh /d/astra-backups              # Windows (Git Bash), диск D:
#
# Копирует свежие farmdb_*.dump и media_*.tar.gz, которых ещё нет в каталоге
# назначения, плюс .env, nginx/certs и ключи тома app_secrets (нужны для полного восстановления —
# храните носитель в безопасном месте, в .env есть пароли).
# Для расписания: cron (Linux) или Планировщик заданий Windows.

set -euo pipefail

DEST="${1:-}"
if [ -z "$DEST" ]; then
  echo "Использование: $0 <каталог назначения>"
  exit 1
fi
cd "$(dirname "$0")/.."
mkdir -p "$DEST"

FILES=$(docker compose exec -T web sh -c 'ls -1 /backups 2>/dev/null' | tr -d '\r' \
  | grep -E '^(farmdb_.*\.dump|media_.*\.tar\.gz)(\.enc)?$' || true)
if [ -z "$FILES" ]; then
  echo "В томе бэкапов нет файлов. Сделайте бэкап: docker compose exec web python manage.py backup_now"
  exit 1
fi

copied=0
for name in $FILES; do
  if [ ! -s "$DEST/$name" ]; then
    docker compose cp "web:/backups/$name" "$DEST/$name"
    copied=$((copied + 1))
  fi
done

[ -f .env ] && cp .env "$DEST/env.backup"
[ -d nginx/certs ] && mkdir -p "$DEST/certs" && cp -r nginx/certs/. "$DEST/certs/"
# Ключи из тома app_secrets (SECRET_KEY, ключ токенов поддержки): без них после
# восстановления на новом сервере все сессии и токены станут недействительны (OPS-L7)
mkdir -p "$DEST/app_secrets"
docker compose cp web:/var/lib/astra/. "$DEST/app_secrets/" >/dev/null 2>&1 || true
chmod 700 "$DEST/app_secrets" 2>/dev/null || true
chmod 600 "$DEST/env.backup" "$DEST"/app_secrets/* "$DEST"/certs/*.key 2>/dev/null || true

echo "Готово: скопировано новых файлов — $copied, каталог: $DEST"
ls -1t "$DEST" | head -5
