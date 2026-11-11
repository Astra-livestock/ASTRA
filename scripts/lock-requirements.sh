#!/bin/bash
# Обновить lock-файлы (точные версии + хэши всех пакетов) после изменения
# requirements.txt или requirements-training.txt. Выполняется в Linux-контейнере
# той же версии Python, что и образ, — результат не зависит от ОС разработчика.
#
#   bash scripts/lock-requirements.sh
#
# requirements.lock          — основной образ (target app)
# requirements-training.lock — дополнительно для образа обучения (target trainer);
#   общие пакеты закреплены теми же версиями, что и в requirements.lock.
set -euo pipefail
cd "$(dirname "$0")/.."
MSYS_NO_PATHCONV=1 docker run --rm \
  -e CUSTOM_COMPILE_COMMAND="bash scripts/lock-requirements.sh" \
  -v "$(pwd):/w" -w /w python:3.12-slim sh -ec "
    pip install -q --root-user-action=ignore pip-tools==7.4.1
    pip-compile -q --generate-hashes --strip-extras --allow-unsafe \
      --output-file requirements.lock requirements.txt
    # ограничения для образа обучения: версии основного lock без хэшей
    grep -E '^[A-Za-z0-9_.-]+==' requirements.lock | sed 's/ *\\\\\$//' > /tmp/constraints.txt
    { echo '-c /tmp/constraints.txt'; cat requirements-training.txt; } > /tmp/training.in
    pip-compile -q --generate-hashes --strip-extras --allow-unsafe --no-emit-index-url \
      --output-file requirements-training.lock /tmp/training.in
    sed -i 's#/tmp/training.in#requirements-training.txt#' requirements-training.lock
    # opencv-python (GUI-сборка, зависимость ultralytics) конфликтует с
    # opencv-python-headless основного образа: оба ставят модуль cv2. Образ
    # обучения ставится с --no-deps и использует headless-сборку той же библиотеки.
    sed -i '/^opencv-python==/,/^[a-z]/{/^[a-z]/!d;/^opencv-python==/d}' requirements-training.lock
    pip install -q --root-user-action=ignore --require-hashes --no-deps -r requirements.lock
    pip check"
echo "requirements.lock и requirements-training.lock обновлены. Пересоберите образы: docker compose up -d --build"
