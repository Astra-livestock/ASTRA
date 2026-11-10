from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import Tenant


class Command(BaseCommand):
    help = "Включить/выключить maintenance_mode для хозяйства (§9.2)"

    def add_arguments(self, parser):
        parser.add_argument("--tenant", required=True, help="UUID тенанта")
        parser.add_argument(
            "--off",
            action="store_true",
            default=False,
            help="Выключить maintenance_mode (по умолчанию — включить)",
        )

    def handle(self, *args, **options):
        tenant_id = options["tenant"]
        try:
            tenant = Tenant.objects.get(pk=tenant_id)
        except Tenant.DoesNotExist:
            raise CommandError(f"Tenant {tenant_id} не найден.") from None

        tenant.maintenance_mode = not options["off"]
        tenant.save(update_fields=["maintenance_mode"])

        state = "ВЫКЛЮЧЕН" if options["off"] else "ВКЛЮЧЁН"
        self.stdout.write(self.style.SUCCESS(
            f"Maintenance mode {state} для «{tenant.name}» ({tenant.id})"
        ))
