#!/bin/bash
# Ручной бэкап: проверенный дамп БД + архив пользовательских файлов.
#   docker compose exec web bash scripts/backup.sh
# Логика общая с ночной задачей (apps/monitoring/tasks/backup.py).
set -euo pipefail
cd "$(dirname "$0")/.."
exec python manage.py backup_now "$@"
