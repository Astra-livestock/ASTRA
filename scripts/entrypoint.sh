#!/bin/bash
# Точка входа всех контейнеров приложения (web, celery-default, celery-beat).
set -e

# ---------------------------------------------------------------------------
# SECRET_KEY: если не задан в .env — генерируется один раз и хранится в томе
# app_secrets, общем для web и Celery. Ключ переживает пересоздание контейнеров.
# ---------------------------------------------------------------------------
# Ключи читаются только владельцем. Том app_secrets
# входит в docs/RUNBOOK.md §10: при `docker compose down -v` ключ меняется,
# и все сессии и токены становятся недействительны.
SECRET_FILE="/var/lib/astra/secret_key"
gen_key() {  # $1 — файл; атомарно, не перезаписывает чужой ключ
    local tmp="$1.$$"
    (umask 077 && python -c "import secrets; print(secrets.token_urlsafe(50))" > "$tmp")
    mv -n "$tmp" "$1"
    rm -f "$tmp"
}
if [ -z "${SECRET_KEY:-}" ] || [[ "${SECRET_KEY}" == change-me* ]]; then
    if [ ! -s "$SECRET_FILE" ]; then
        gen_key "$SECRET_FILE"
        echo "=== Сгенерирован SECRET_KEY (том app_secrets) ==="
    fi
    chmod 600 "$SECRET_FILE" 2>/dev/null || true   # ключи, созданные до umask
    SECRET_KEY="$(cat "$SECRET_FILE")"
    export SECRET_KEY
    echo "=== SECRET_KEY: из файла тома app_secrets ==="
else
    echo "=== SECRET_KEY: из переменной окружения (.env) ==="
fi

# Отдельный ключ подписи служебных токенов поддержки (issue_support_token)
SUPPORT_KEY_FILE="/var/lib/astra/support_jwt_key"
if [ -z "${SUPPORT_JWT_SIGNING_KEY:-}" ]; then
    [ -s "$SUPPORT_KEY_FILE" ] || gen_key "$SUPPORT_KEY_FILE"
    chmod 600 "$SUPPORT_KEY_FILE" 2>/dev/null || true
fi

# Только web-контейнер выполняет migrate + collectstatic (иначе параллельные migrate мешают друг другу).
# Celery-сервисы стартуют после того, как web стал healthy (depends_on).
if [ "$1" = "gunicorn" ]; then
    echo "=== Applying database migrations ==="
    if ! python manage.py migrate --noinput; then
        echo "!!! Миграции не применились. Контейнер будет перезапущен."
        echo "!!! Откат: bash scripts/deploy.sh <предыдущая версия> или восстановление бэкапа."
        sleep 30   # не крутить перезапуски в плотном цикле
        exit 1
    fi

    # Предупреждения конфигурации (пароли по умолчанию, dev-значения .env,
    # ВетИС) — в журнал при каждом старте; запуск не блокируют.
    python manage.py check --deploy --fail-level CRITICAL 2>&1 | grep -E "WARNINGS|\?:|^\S+\.W" || true

    echo "=== Collecting static files ==="
    python manage.py collectstatic --noinput

    # Демо-данные (хозяйство, пользователи с паролем testpass123, животные).
    # Только в ПУСТУЮ базу: на рабочей базе ничего не создаётся и удалённые
    # демо-учётки не появляются снова.
    case "${DEMO_DATA:-false}" in
        1|true|True|TRUE|yes)
            echo "=== Demo data (DEMO_DATA=${DEMO_DATA}, DEMO_LANGUAGE=${DEMO_LANGUAGE:-ru}) ==="
            python manage.py seed_test_data --only-if-empty --allow-demo-passwords --language "${DEMO_LANGUAGE:-ru}"
            ;;
    esac
fi

echo "=== Starting: $* ==="
exec "$@"
