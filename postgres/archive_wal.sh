#!/bin/sh
# archive_command PostgreSQL: сжатая копия WAL-сегмента в том pg_wal_archive.
#   archive_command = 'sh /etc/postgresql/archive_wal.sh %p %f'
#
# Ненулевой код возврата = PostgreSQL повторит попытку и НЕ удалит сегмент
# из pg_wal — ошибки здесь не глушатся (рост pg_wal виден в pg_stat_archiver).
#
# Срок хранения архива определяет еженедельная базовая копия
# (apps/monitoring/tasks/basebackup.py): WAL старше самой старой хранимой
# базовой копии удаляется там. WAL_ARCHIVE_DAYS — страховочный предел на
# случай, если базовые копии не делаются (по умолчанию 30 дней).
set -eu

SRC="$1"   # %p — путь к сегменту относительно PGDATA
NAME="$2"  # %f — имя сегмента
ARCHIVE="/var/lib/postgresql/wal_archive"
DEST="$ARCHIVE/$NAME.gz"

if [ -s "$DEST" ]; then
    # Повтор после сбоя — допустим, только если содержимое совпадает.
    # Иное содержимое с тем же именем (например, после пересоздания кластера)
    # — ошибка: документация PostgreSQL требует не перезаписывать архив молча.
    if gzip -dc "$DEST" | cmp -s - "$SRC"; then
        exit 0
    fi
    echo "archive_wal: $NAME уже есть в архиве с другим содержимым — проверьте том pg_wal_archive" >&2
    exit 1
fi

gzip -c "$SRC" > "$DEST.tmp"
sync "$DEST.tmp" 2>/dev/null || sync   # данные на диске до подтверждения PostgreSQL
mv "$DEST.tmp" "$DEST"
sync "$ARCHIVE" 2>/dev/null || sync

# Хранение: сегменты старше начала самой старой хранимой базовой копии не
# нужны для восстановления. Метку пишет задача basebackup (том бэкапов).
KEEP_FROM_FILE="/backups/.wal_keep_from"

# wal_older A B — истина, если сегмент A старше B. Имя = 3 шестнадцатеричные
# части по 8 знаков (timeline, log, seg); сравниваем числа, а не строки
# (строковое сравнение в busybox зависит от локали).
wal_older() {
    for i in 0 8 16; do
        a=$(printf '%d' "0x$(echo "$1" | cut -c$((i + 1))-$((i + 8)))")
        b=$(printf '%d' "0x$(echo "$2" | cut -c$((i + 1))-$((i + 8)))")
        [ "$a" -lt "$b" ] && return 0
        [ "$a" -gt "$b" ] && return 1
    done
    return 1
}
if [ -s "$KEEP_FROM_FILE" ]; then
    KEEP_FROM=$(cat "$KEEP_FROM_FILE")
    for f in "$ARCHIVE"/*.gz; do
        [ -e "$f" ] || continue
        seg=$(basename "$f" .gz)
        # имена WAL одной длины сравниваются как строки (timeline+номер сегмента)
        if [ "${#seg}" -eq 24 ] && wal_older "$seg" "$KEEP_FROM"; then
            rm -f "$f"
        fi
    done
fi
# Страховочный предел, если базовые копии не делаются
find "$ARCHIVE" -name '*.gz' -type f -mtime +"${WAL_ARCHIVE_DAYS:-30}" -delete
