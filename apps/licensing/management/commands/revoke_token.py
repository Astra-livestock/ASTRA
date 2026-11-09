"""
Отозвать ранее выданный support / temp_admin / emergency JWT (§5.3).

Запись кладётся в TokenBlacklist — сигнал кешит статус в Redis,
BlacklistAwareJWTAuthentication отвергает такой токен немедленно.

Пример:
    python manage.py revoke_token --jti 7c9e...  --type support --reason "инцидент X закрыт"
"""
from __future__ import annotations

from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.licensing.models import TokenBlacklist

ALLOWED_TYPES = {"support", "temp_admin", "emergency"}


class Command(BaseCommand):
    help = "Добавить jti в TokenBlacklist — моментальный revoke (§5.3)."

    def add_arguments(self, parser):
        parser.add_argument("--jti", required=True, help="UUID из поля jti выданного токена")
        parser.add_argument("--type", required=True, choices=sorted(ALLOWED_TYPES))
        parser.add_argument("--reason", default="", help="Причина отзыва (для аудита)")
        parser.add_argument(
            "--expires-hours",
            type=int,
            default=72,
            help="Срок хранения записи до автоочистки (дефолт 72ч — достаточно для любого access_token)",
        )

    def handle(self, *args, **options):
        jti = options["jti"]
        token_type = options["type"]
        if token_type not in ALLOWED_TYPES:
            raise CommandError(f"--type должен быть одним из {sorted(ALLOWED_TYPES)}")

        if TokenBlacklist.objects.filter(jti=jti).exists():
            self.stdout.write(self.style.WARNING(f"jti {jti} уже в blacklist."))
            return

        expires_at = timezone.now() + timedelta(hours=options["expires_hours"])
        entry = TokenBlacklist.objects.create(
            jti=jti,
            token_type=token_type,
            expires_at=expires_at,
            reason=options["reason"] or "",
        )
        self.stdout.write(self.style.SUCCESS(
            f"Token {token_type} jti={entry.jti} отозван. Записи истечёт {entry.expires_at.isoformat()}."
        ))
