"""
Резервная копия «прямо сейчас» — та же логика, что у ночной задачи
(проверенный дамп + архив media), но синхронно и с понятным выводом.

    docker compose exec web python manage.py backup_now
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.monitoring.tasks.backup import BackupError, archive_media, dump_database


class Command(BaseCommand):
    help = "Создать проверенный бэкап базы и пользовательских файлов в BACKUP_DIR"

    def add_arguments(self, parser):
        parser.add_argument("--no-media", action="store_true", help="Только база данных")

    def handle(self, *args, **opts):
        import os

        backup_dir = settings.BACKUP_DIR
        os.makedirs(backup_dir, exist_ok=True)
        ts = timezone.localtime().strftime("%Y%m%d_%H%M%S")
        try:
            dump = dump_database(backup_dir, ts)
            self.stdout.write(self.style.SUCCESS(f"База: {dump} ({dump.stat().st_size} байт, проверен pg_restore)"))
            self.stdout.write(f"BACKUP_PATH={dump}")  # для scripts/deploy.sh: точное имя, включая .enc
            if not opts["no_media"]:
                media = archive_media(backup_dir, ts)
                if media:
                    self.stdout.write(self.style.SUCCESS(f"Файлы: {media} ({media.stat().st_size} байт)"))
        except (BackupError, OSError) as exc:
            raise CommandError(f"Бэкап не выполнен: {exc}") from exc
