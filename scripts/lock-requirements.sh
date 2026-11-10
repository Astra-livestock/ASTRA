#!/bin/bash
# Обновить requirements.lock (точные версии + хэши всех пакетов) после
# изменения requirements.txt. Выполняется в Linux-контейнере той же версии
# Python, что и образ приложения, — результат не зависит от ОС разработчика.
#
#   bash scripts/lock-requirements.sh
set -euo pipefail
cd "$(dirname "$0")/.."
MSYS_NO_PATHCONV=1 docker run --rm \
  -e CUSTOM_COMPILE_COMMAND="bash scripts/lock-requirements.sh" \
  -v "$(pwd):/w" -w /w python:3.12-slim sh -c "
    pip install -q --root-user-action=ignore pip-tools==7.4.1 &&
    pip-compile -q --generate-hashes --strip-extras --allow-unsafe \
      --output-file requirements.lock requirements.txt &&
    pip install -q --root-user-action=ignore --require-hashes --no-deps -r requirements.lock &&
    pip check"
echo "requirements.lock обновлён. Пересоберите образ: docker compose up -d --build"
