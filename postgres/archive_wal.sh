#!/bin/sh
# archive_command PostgreSQL: сжатая копия WAL-сегмента в том pg_wal_archive.
#   archive_command = 'sh /etc/postgresql/archive_wal.sh %p %f'
#
# Ненулевой код возврата = PostgreSQL повторит попытку и НЕ удалит сегмент
# из pg_wal. Поэтому ошибки здесь не глушатся: при недоступном архиве рост
# pg_wal виден в pg_stat_archiver.failed_count и в логах postgres.
#
# Хранение: WAL_ARCHIVE_DAYS (по умолчанию 7) суток; старые файлы удаляются.
set -eu

SRC="$1"   # %p — путь к сегменту относительно PGDATA
NAME="$2"  # %f — имя сегмента
ARCHIVE="/var/lib/postgresql/wal_archive"
DEST="$ARCHIVE/$NAME.gz"

# Повторная архивация после сбоя между копированием и подтверждением —
# сегмент уже в архиве, повторно не пишем.
if [ -s "$DEST" ]; then
    exit 0
fi

gzip -c "$SRC" > "$DEST.tmp"
mv "$DEST.tmp" "$DEST"

find "$ARCHIVE" -name '*.gz' -type f -mtime +"${WAL_ARCHIVE_DAYS:-7}" -delete
