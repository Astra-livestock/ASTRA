"""
Management-команда: синхронизация справочников Цербера в локальный кэш.

Использование:
    python manage.py refresh_vetis_dictionaries                 # все справочники
    python manage.py refresh_vetis_dictionaries --dict species  # только один

В production запускается Celery-beat раз в сутки (см. config/settings/base.py),
а эта команда — способ экстренной пересинхронизации администратором.
"""
from django.core.management.base import BaseCommand, CommandError

from apps.integration.dictionaries import (
    refresh_all_dictionaries,
    refresh_dictionary,
)
from apps.integration.models import VetisDictionaryEntry


class Command(BaseCommand):
    help = "Обновить локальный кэш справочников ВетИС (Цербер)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dict",
            dest="dict_name",
            choices=[v for v, _ in VetisDictionaryEntry.DictName.choices],
            help="Имя справочника. По умолчанию обновляются все.",
        )

    def handle(self, *args, **options):
        dict_name = options.get("dict_name")
        try:
            results = (
                [refresh_dictionary(dict_name)]
                if dict_name
                else refresh_all_dictionaries()
            )
        except NotImplementedError as exc:
            raise CommandError(str(exc)) from exc

        total_fetched = sum(r.fetched for r in results)
        total_created = sum(r.created for r in results)
        total_updated = sum(r.updated for r in results)
        total_deactivated = sum(r.deactivated for r in results)

        for r in results:
            self.stdout.write(
                f"  [{r.dict_name}] fetched={r.fetched} "
                f"created={r.created} updated={r.updated} "
                f"deactivated={r.deactivated} ({r.duration_ms}ms)"
            )
        self.stdout.write(
            self.style.SUCCESS(
                f"\nГотово. Всего: fetched={total_fetched} created={total_created} "
                f"updated={total_updated} deactivated={total_deactivated}"
            )
        )
