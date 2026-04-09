#!/bin/bash
set -e

# Только web-контейнер выполняет migrate + collectstatic (FIX P1: migration stampede)
if [ "$1" = "gunicorn" ]; then
    echo "=== Applying database migrations ==="
    python manage.py migrate --noinput

    echo "=== Collecting static files ==="
    python manage.py collectstatic --noinput
fi

echo "=== Starting: $@ ==="
exec "$@"
