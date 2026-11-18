#!/bin/bash
# Копирование бэкапов С СЕРВЕРА на внешний носитель / другой диск (запускать
# на хосте, в папке проекта). Бэкапы внутри Docker-тома лежат на том же диске,
# что и база: при отказе диска пропадут оба.
#
#   bash scripts/export_backups.sh /mnt/usb/astra-backups              # Linux
#   bash scripts/export_backups.sh /d/astra-backups                    # Windows (Git Bash), диск D:
#   bash scripts/export_backups.sh /mnt/usb/astra-backups --with-pitr  # + базовая копия и WAL
#
# Что копируется:
#   * farmdb_*.dump и media_*.tar.gz (в т.ч. .enc). В профиле S3 архив media
#     содержит и объекты хранилища;
#   * .env, nginx/certs и ключи тома app_secrets — без них восстановление на
#     новом сервере неполное (храните носитель в безопасном месте: в .env пароли);
#   * --with-pitr: последняя базовая копия base_* и архив WAL — для
#     восстановления на момент времени после потери сервера (scripts/pitr_restore.sh).
#
# Надёжность: файл пишется под временным именем *.part и получает рабочее имя
# только после сверки SHA-256 с исходным. Уже скопированный файл повторно
# сверяется и при расхождении (обрыв прошлой копии) копируется заново. Итоговые
# суммы — в SHA256SUMS (проверка: cd <каталог> && sha256sum -c SHA256SUMS).
# Любая ошибка копирования — код возврата 1.
# Для расписания: cron (Linux) или Планировщик заданий Windows.

set -euo pipefail

DEST="${1:-}"
WITH_PITR=false
[ "${2:-}" = "--with-pitr" ] && WITH_PITR=true
if [ -z "$DEST" ] || { [ -n "${2:-}" ] && [ "$WITH_PITR" != true ]; }; then
  echo "Использование: $0 <каталог назначения> [--with-pitr]"
  exit 1
fi
cd "$(dirname "$0")/.."
mkdir -p "$DEST"
export MSYS_NO_PATHCONV=1  # Git Bash на Windows не должен переписывать пути контейнера

if command -v sha256sum > /dev/null; then sha() { sha256sum "$1" | cut -d' ' -f1; }
else sha() { shasum -a 256 "$1" | cut -d' ' -f1; }
fi
remote_sha() { docker compose exec -T "$1" sha256sum "$2" | cut -d' ' -f1 | tr -d '\r'; }

# Копирует файл из контейнера с проверкой суммы. $1 — сервис, $2 — путь в контейнере, $3 — имя в DEST.
copied=0
copy_checked() {
  local svc="$1" src="$2" name="$3" want
  want=$(remote_sha "$svc" "$src")
  [ -n "$want" ] || { echo "ОШИБКА: не удалось прочитать $src"; exit 1; }
  if [ -s "$DEST/$name" ] && [ "$(sha "$DEST/$name")" = "$want" ]; then
    echo "$want  $name" >> "$DEST/SHA256SUMS.new"
    return
  fi
  docker compose cp "$svc:$src" "$DEST/$name.part"
  if [ "$(sha "$DEST/$name.part")" != "$want" ]; then
    rm -f "$DEST/$name.part"
    echo "ОШИБКА: сумма $name не совпала после копирования"; exit 1
  fi
  mv -f "$DEST/$name.part" "$DEST/$name"
  echo "$want  $name" >> "$DEST/SHA256SUMS.new"
  copied=$((copied + 1))
}

FILES=$(docker compose exec -T web sh -c 'ls -1 /backups 2>/dev/null' | tr -d '\r' \
  | grep -E '^(farmdb_.*\.dump|media_.*\.tar\.gz)(\.enc)?$' || true)
if [ -z "$FILES" ]; then
  echo "В томе бэкапов нет файлов. Сделайте бэкап: docker compose exec web python manage.py backup_now"
  exit 1
fi
rm -f "$DEST/SHA256SUMS.new" "$DEST"/*.part
for name in $FILES; do
  copy_checked web "/backups/$name" "$name"
done

if [ "$WITH_PITR" = true ]; then
  BASE=$(docker compose exec -T web sh -c 'ls -1d /backups/base_* 2>/dev/null | tail -1' | tr -d '\r')
  [ -n "$BASE" ] || { echo "ОШИБКА: базовой копии нет (docs/RUNBOOK.md, раздел 1)"; exit 1; }
  name="$(basename "$BASE").tar"
  docker compose exec -T web sh -c "tar -C /backups -cf /tmp/$name $(basename "$BASE")"
  copy_checked web "/tmp/$name" "$name"
  docker compose exec -T web rm -f "/tmp/$name"
  # архив WAL целиком: сегменты только добавляются, поэтому копия заменяется новой
  docker compose exec -T db sh -c "tar -C /var/lib/postgresql -cf /tmp/wal_archive.tar wal_archive"
  copy_checked db /tmp/wal_archive.tar wal_archive.tar
  docker compose exec -T db rm -f /tmp/wal_archive.tar
fi
mv -f "$DEST/SHA256SUMS.new" "$DEST/SHA256SUMS"

[ -f .env ] && cp .env "$DEST/env.backup"
# Ключ сертификата создаёт контейнер certs от root (права 600): копируем через nginx
if [ -d nginx/certs ]; then
  mkdir -p "$DEST/certs"
  docker compose cp nginx:/etc/nginx/certs/. "$DEST/certs/" > /dev/null     || { echo "ОШИБКА: сертификаты nginx не скопированы"; exit 1; }
fi
# Ключи из тома app_secrets (SECRET_KEY, ключ токенов поддержки): без них после
# восстановления на новом сервере все сессии и токены станут недействительны
mkdir -p "$DEST/app_secrets"
if ! docker compose cp web:/var/lib/astra/. "$DEST/app_secrets/" > /dev/null; then
  echo "ОШИБКА: ключи тома app_secrets не скопированы"; exit 1
fi
chmod 700 "$DEST/app_secrets" 2>/dev/null || true
chmod 600 "$DEST/env.backup" "$DEST"/app_secrets/* "$DEST"/certs/*.key 2>/dev/null || true

echo "Готово: скопировано новых файлов — $copied, все суммы сверены, каталог: $DEST"
ls -1t "$DEST" | head -5
