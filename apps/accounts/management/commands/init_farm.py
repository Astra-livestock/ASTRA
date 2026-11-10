"""
Создать хозяйство и его первого администратора (рабочая установка).

    docker compose exec web python manage.py init_farm --name "ООО Ферма" --email admin@ferma.ru
    (пароль будет запрошен интерактивно и проверен валидаторами)

Без терминала (скрипты): --password "..." или переменная INIT_FARM_PASSWORD.
Пароля по умолчанию нет (раньше был changeme1234 — .full-review S-H3).
"""
import getpass
import os

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import Tenant, User


class Command(BaseCommand):
    help = "Создать хозяйство и администратора (пароль запрашивается и проверяется)"

    def add_arguments(self, parser):
        parser.add_argument("--name", default="Пилотное хозяйство", help="Название хозяйства")
        parser.add_argument("--email", required=True, help="Email администратора")
        parser.add_argument("--password", help="Пароль (лучше не передавать в командной строке)")
        parser.add_argument("--first-name", default="Администратор")
        parser.add_argument(
            "--modules", default="species_mrs",
            help="Видовые модули через запятую: species_mrs,species_cattle_dairy,species_cattle_beef,species_equine",
        )

    def _password(self, opts, user):
        password = opts["password"] or os.environ.get("INIT_FARM_PASSWORD", "")
        if not password:
            if not self.stdin_isatty():
                raise CommandError("Пароль не задан: укажите --password или INIT_FARM_PASSWORD.")
            password = getpass.getpass("Пароль администратора: ")
            if password != getpass.getpass("Повторите пароль: "):
                raise CommandError("Пароли не совпадают.")
        try:
            validate_password(password, user=user)
        except ValidationError as exc:
            raise CommandError("Пароль не принят: " + " ".join(exc.messages)) from exc
        return password

    @staticmethod
    def stdin_isatty():
        import sys

        return sys.stdin is not None and sys.stdin.isatty()

    def handle(self, *args, **opts):
        email = opts["email"].strip().lower()
        if User.objects.filter(email=email).exists():
            raise CommandError(f"Пользователь {email} уже существует.")

        probe = User(email=email, first_name=opts["first_name"])
        password = self._password(opts, probe)

        modules = [m.strip() for m in opts["modules"].split(",") if m.strip()]
        tenant, created = Tenant.objects.get_or_create(
            name=opts["name"], defaults={"species_modules": modules},
        )
        self.stdout.write(
            self.style.SUCCESS(f"Создано хозяйство: {tenant.name}") if created
            else f"Хозяйство уже существует: {tenant.name}",
        )
        User.objects.create_user(
            email=email, password=password, role="admin", tenant=tenant,
            is_staff=True, first_name=opts["first_name"],
        )
        self.stdout.write(self.style.SUCCESS(f"Создан администратор: {email}. Вход: https://<сервер>/"))
