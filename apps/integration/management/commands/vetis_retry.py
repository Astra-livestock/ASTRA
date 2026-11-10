"""
Повторить обработку проблемных событий обмена с ВетИС.

    python manage.py vetis_retry --status dead_letter
    python manage.py vetis_retry --id <uuid> [--id <uuid> ...]
    python manage.py vetis_retry --status rejected --tenant <uuid> --dry-run
"""
from django.core.management.base import BaseCommand, CommandError

from apps.integration.models import OutboxEvent
from apps.integration.services import RETRYABLE_STATUSES, OutboxRetryError, retry_outbox_event


class Command(BaseCommand):
    help = "Вернуть проблемные события ВетИС (DEAD_LETTER/FAILED/REJECTED/EXPIRED/MANUAL) в обработку"

    def add_arguments(self, parser):
        parser.add_argument("--id", action="append", default=[], help="ID события (можно несколько)")
        parser.add_argument("--status", choices=[s.value for s in RETRYABLE_STATUSES])
        parser.add_argument("--tenant", help="Ограничить хозяйством (UUID)")
        parser.add_argument("--dry-run", action="store_true", help="Только показать, что будет сделано")

    def handle(self, *args, **opts):
        if not opts["id"] and not opts["status"]:
            raise CommandError("Укажите --id или --status.")
        qs = OutboxEvent.objects.all()
        if opts["id"]:
            qs = qs.filter(pk__in=opts["id"])
        if opts["status"]:
            qs = qs.filter(status=opts["status"])
        if opts["tenant"]:
            qs = qs.filter(tenant_id=opts["tenant"])

        done = 0
        for event in qs.order_by("created_at"):
            label = f"{event.pk} {event.event_type} [{event.status}]"
            if opts["dry_run"]:
                self.stdout.write(f"будет повторено: {label}")
                continue
            try:
                outcome = retry_outbox_event(event)
                done += 1
                self.stdout.write(self.style.SUCCESS(f"{label}: {outcome}"))
            except OutboxRetryError as exc:
                self.stdout.write(self.style.WARNING(f"{label}: пропущено — {exc}"))
        if not opts["dry_run"]:
            self.stdout.write(f"Готово: {done}")
