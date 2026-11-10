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

# Отдельный ключ подписи служебных токенов поддержки (issue_support_token)
SUPPORT_KEY_FILE="/var/lib/astra/support_jwt_key"
if [ -z "${SUPPORT_JWT_SIGNING_KEY:-}" ] && [ ! -s "$SUPPORT_KEY_FILE" ]; then
    tmp="${SUPPORT_KEY_FILE}.$$"
    python -c "import secrets; print(secrets.token_urlsafe(50))" > "$tmp"
    mv -n "$tmp" "$SUPPORT_KEY_FILE"
    rm -f "$tmp"
fi

# Только web-контейнер выполняет migrate + collectstatic (FIX P1: migration stampede).
# Celery-сервисы стартуют после того, как web стал healthy (depends_on).
if [ "$1" = "gunicorn" ]; then
    echo "=== Applying database migrations ==="
    if ! python manage.py migrate --noinput; then
        echo "!!! Миграции не применились. Контейнер будет перезапущен."
        echo "!!! Откат: bash scripts/deploy.sh <предыдущая версия> или восстановление бэкапа."
        sleep 30   # не крутить перезапуски в плотном цикле
        exit 1
    fi

    echo "=== Collecting static files ==="
    python manage.py collectstatic --noinput

    # Демо-данные (хозяйство, пользователи с паролем testpass123, животные).
    # Только в ПУСТУЮ базу: на рабочей базе ничего не создаётся и удалённые
    # демо-учётки не появляются снова.
    case "${DEMO_DATA:-false}" in
        1|true|True|TRUE|yes)
            echo "=== Demo data (DEMO_DATA=${DEMO_DATA}) ==="
            python manage.py seed_test_data --only-if-empty --allow-demo-passwords
            ;;
    esac
fi

echo "=== Starting: $* ==="
exec "$@"
