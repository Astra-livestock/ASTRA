"""
Вернуть файлы из MEDIA_ROOT в нелокальное хранилище (S3) после восстановления.

restore.sh --with-media распаковывает архив в MEDIA_ROOT. В профиле S3 приложение
читает файлы из бакета, поэтому после восстановления на новом сервере:

    docker compose exec web python manage.py upload_media_to_storage

Загружаются только отсутствующие в хранилище файлы или файлы другого размера;
повторный запуск безопасен. Каждый файл проверяется по размеру после загрузки.

Uploads files restored into MEDIA_ROOT back to a non-local (S3) storage.
"""
from pathlib import Path

from django.conf import settings
from django.core.files import File
from django.core.files.storage import FileSystemStorage, default_storage
from django.core.management.base import BaseCommand, CommandError

from apps.monitoring.tasks.backup import MEDIA_EXCLUDE


class Command(BaseCommand):
    help = "Загрузить файлы из MEDIA_ROOT в хранилище S3 (после восстановления из бэкапа)"

    def handle(self, *args, **opts):
        if isinstance(default_storage, FileSystemStorage):
            self.stdout.write("Хранилище локальное: файлы уже на месте, загружать нечего.")
            return
        root = Path(settings.MEDIA_ROOT)
        uploaded = skipped = 0
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            rel = path.relative_to(root)
            if rel.parts[0] in MEDIA_EXCLUDE or rel.parts[0].startswith("."):
                continue
            name, size = rel.as_posix(), path.stat().st_size
            if default_storage.exists(name):
                if default_storage.size(name) == size:
                    skipped += 1
                    continue
                default_storage.delete(name)
            with path.open("rb") as fh:
                saved = default_storage.save(name, File(fh))
            if saved != name or default_storage.size(name) != size:
                raise CommandError(f"Файл не загружен полностью: {name}")
            uploaded += 1
        self.stdout.write(self.style.SUCCESS(f"Загружено: {uploaded}, уже были в хранилище: {skipped}"))
