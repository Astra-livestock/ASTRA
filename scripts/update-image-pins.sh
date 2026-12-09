#!/bin/bash
# Обновить закрепление (digest) Docker-образов в docker-compose*.yml, Dockerfile
# и nginx/Dockerfile.
#
# Образы закреплены как «тег@sha256:digest»: сборка и запуск воспроизводимы и
# защищены от подмены образа в реестре; тег оставлен для читаемости. Этот скрипт
# скачивает текущую версию каждого тега и подставляет её digest — запускайте
# его осознанно (например, раз в месяц ради security-обновлений), затем
# пересоберите стек и прогоните тесты. CI проверяет, что все образы закреплены.
#
#   bash scripts/update-image-pins.sh
set -euo pipefail
cd "$(dirname "$0")/.."

FILES="docker-compose.yml docker-compose.dev.yml Dockerfile nginx/Dockerfile"
TAGS=$(grep -hoE '[a-z0-9][a-z0-9./-]*:[0-9][a-z0-9.-]*(-alpine|-slim)?@sha256:[0-9a-f]{64}' $FILES | sed 's/@sha256.*//' | sort -u)

for tag in $TAGS; do
  docker pull -q "$tag" > /dev/null
  repo="${tag%%:*}"
  digest=$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$tag" | grep -m1 "^${repo}@" | sed 's/.*@//')
  [ -n "$digest" ] || { echo "Не удалось получить digest для $tag"; exit 1; }
  for f in $FILES; do
    sed -i.bak -E "s#(${tag//./\.})@sha256:[0-9a-f]{64}#\1@${digest}#g" "$f" && rm -f "$f.bak"
  done
  echo "$tag -> $digest"
done
echo "Готово. Проверьте: docker compose up -d --build && pytest"
