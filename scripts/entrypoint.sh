#!/bin/bash
# Точка входа всех контейнеров приложения (web, celery-default, celery-beat).
set -e

# ---------------------------------------------------------------------------
# SECRET_KEY: если не задан в .env — генерируется один раз и хранится в томе
# app_secrets, общем для web и Celery. Ключ переживает пересоздание контейнеров.
# ---------------------------------------------------------------------------
SECRET_FILE="/var/lib/astra/secret_key"
if [ -z "${SECRET_KEY:-}" ] || [[ "${SECRET_KEY}" == change-me* ]]; then
    if [ ! -s "$SECRET_FILE" ]; then
        tmp="${SECRET_FILE}.$$"
        python -c "import secrets; print(secrets.token_urlsafe(50))" > "$tmp"
        mv -n "$tmp" "$SECRET_FILE"   # атомарно; не перезаписывает чужой ключ
        rm -f "$tmp"
        echo "=== Сгенерирован SECRET_KEY (том app_secrets) ==="
    fi
    SECRET_KEY="$(cat "$SECRET_FILE")"
    export SECRET_KEY
fi

# Только web-контейнер выполняет migrate + collectstatic (FIX P1: migration stampede).
# Celery-сервисы стартуют после того, как web стал healthy (depends_on).
if [ "$1" = "gunicorn" ]; then
    echo "=== Applying database migrations ==="
    python manage.py migrate --noinput

    echo "=== Collecting static files ==="
    python manage.py collectstatic --noinput

    # Демо-данные (хозяйство, пользователи, животные). Команда идемпотентна:
    # при повторном запуске существующие записи не дублируются.
    case "${DEMO_DATA:-false}" in
        1|true|True|TRUE|yes)
            echo "=== Loading demo data (DEMO_DATA=${DEMO_DATA}) ==="
            python manage.py seed_test_data
            ;;
    esac
fi

echo "=== Starting: $* ==="
exec "$@"
