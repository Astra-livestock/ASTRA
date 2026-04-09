from django.core.management.base import BaseCommand

from apps.accounts.models import Tenant, User


class Command(BaseCommand):
    help = "Создать начальный Tenant и admin-пользователя для пилота"

    def add_arguments(self, parser):
        parser.add_argument("--name", default="Пилотное хозяйство", help="Название хозяйства")
        parser.add_argument("--email", default="admin@farm.local", help="Email администратора")
        parser.add_argument("--password", default="changeme1234", help="Пароль администратора")

    def handle(self, *args, **options):
        tenant, created = Tenant.objects.get_or_create(
            name=options["name"],
            defaults={"species_modules": ["species_mrs"]},
        )
        if created:
            self.stdout.write(self.style.SUCCESS(f"Создано хозяйство: {tenant.name} ({tenant.id})"))
        else:
            self.stdout.write(f"Хозяйство уже существует: {tenant.name} ({tenant.id})")

        if not User.objects.filter(email=options["email"]).exists():
            user = User.objects.create_user(
                email=options["email"],
                password=options["password"],
                role="admin",
                tenant=tenant,
                is_staff=True,
                first_name="Администратор",
            )
            self.stdout.write(self.style.SUCCESS(f"Создан admin: {user.email}"))
        else:
            self.stdout.write(f"Пользователь {options['email']} уже существует")
