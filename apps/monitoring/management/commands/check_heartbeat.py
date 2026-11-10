"""
Healthcheck контейнера celery-beat: код 0, если задача heartbeat (beat → worker)
выполнялась не позже --max-age секунд назад.
"""
import sys

from django.core.management.base import BaseCommand

from apps.monitoring.tasks.health import heartbeat_age_seconds


class Command(BaseCommand):
    help = "Проверить свежесть heartbeat планировщика/воркера Celery"

    def add_arguments(self, parser):
        parser.add_argument("--max-age", type=int, default=300)

    def handle(self, *args, **opts):
        age = heartbeat_age_seconds()
        if age is None or age > opts["max_age"]:
            self.stderr.write(f"heartbeat устарел: {age}")
            sys.exit(1)
        self.stdout.write(f"heartbeat ok ({int(age)} с)")
