#!/usr/bin/env bash
# Обновляет каталоги переводов (locale/en) и компилирует .mo.
# Нужен gettext, поэтому всё выполняется в контейнере python:3.12-slim.
# Запуск из корня репозитория: bash scripts/update-translations.sh
set -euo pipefail

DJANGO_VERSION="$(grep -i '^django==' requirements.txt | cut -d= -f3)"
# маски в одинарных кавычках: их разворачивает makemessages, а не shell в контейнере
IGNORE="-i 'venv/*' -i '.venv/*' -i 'node_modules/*' -i 'static/vendor/*' -i 'staticfiles/*' -i 'docs/*' -i 'scripts/*' -i 'locale/*'"
OWNER="$(id -u):$(id -g)"

MSYS_NO_PATHCONV=1 docker run --rm -v "$(pwd):/src" -w /src python:3.12-slim sh -c "
  set -e
  apt-get update -qq >/dev/null && apt-get install -y -qq gettext >/dev/null
  pip install -q 'Django==${DJANGO_VERSION}'
  django-admin makemessages -l en --add-location file --no-obsolete ${IGNORE} -i '*/tests/*' -i '*/migrations/*'
  django-admin makemessages -l en -d djangojs --add-location file --no-obsolete ${IGNORE} -i 'templates/*'
  for d in django djangojs; do
    msgfmt --check -o locale/en/LC_MESSAGES/\$d.mo locale/en/LC_MESSAGES/\$d.po
  done
  chown -R ${OWNER} locale
"
echo "Готово. Строки без перевода: grep -B1 '^msgstr \"\"\$' locale/en/LC_MESSAGES/*.po"
