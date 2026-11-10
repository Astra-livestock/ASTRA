"""
Выдать support / temp_admin / emergency JWT-токен (§5.3).

Use cases:
    - Разработчику нужен временный доступ к серверу клиента для диагностики.
    - Клиент потерял admin-доступ — временный админ из нашей поддержки.
    - Emergency-unlock после 30 дней закрытой лицензии.

Принципы:
    - Короткий TTL (по умолчанию 8 часов, максимум 72).
    - Каждое действие такого пользователя идёт в UserActionLog(is_support=True).
    - jti сохраняется в выводе команды — чтобы можно было отозвать через revoke_token.
    - Пользователь с нужной ролью создаётся при отсутствии; email уникален.

Примеры:
    python manage.py issue_support_token --email support@farm.dev --role support --tenant <uuid>
    python manage.py issue_support_token --email admin-temp@x.ru --role temp_admin --tenant <uuid> --hours 24
"""
from __future__ import annotations

from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken

from apps.accounts.models import Tenant, User

ALLOWED_ROLES = {"support", "temp_admin", "emergency"}
MAX_HOURS = 72


class Command(BaseCommand):
    help = "Выдать short-lived JWT для support / temp_admin / emergency (§5.3)."

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True)
        parser.add_argument("--role", required=True, choices=sorted(ALLOWED_ROLES))
        parser.add_argument("--tenant", required=True, help="UUID хозяйства")
        parser.add_argument("--hours", type=int, default=8, help="TTL в часах (максимум 72)")
        parser.add_argument("--reason", default="", help="Комментарий для аудита")

    def handle(self, *args, **options):
        hours = options["hours"]
        if not 1 <= hours <= MAX_HOURS:
            raise CommandError(f"--hours должен быть в диапазоне 1..{MAX_HOURS}")

        role = options["role"]
        if role not in ALLOWED_ROLES:
            raise CommandError(f"--role должен быть одним из {sorted(ALLOWED_ROLES)}")

        try:
            tenant = Tenant.objects.get(pk=options["tenant"])
        except Tenant.DoesNotExist:
            raise CommandError(f"Tenant {options['tenant']} не найден.") from None

        # role=emergency на уровне User модели не существует (только в TokenBlacklist),
        # для User используем temp_admin при emergency-unlock.
        user_role = "temp_admin" if role == "emergency" else role

        from apps.accounts.authentication import SERVICE_ROLES, SUPPORT_SCOPE, support_token_backend

        backend = support_token_backend()
        if backend is None:
            raise CommandError(
                "SUPPORT_JWT_SIGNING_KEY не задан. В Docker он генерируется автоматически; "
                "вне Docker задайте его в .env (отдельно от SECRET_KEY)."
            )

        email = options["email"].strip().lower()
        user = User.objects.filter(email=email).first()
        if user is None:
            user = User.objects.create_user(email=email, password=None, role=user_role,
                                            tenant=tenant, is_active=True)
            user.set_unusable_password()  # вход только по служебному токену
            user.save(update_fields=["password"])
        elif user.role not in SERVICE_ROLES:
            # раньше команда молча превращала реального сотрудника в temp_admin
            raise CommandError(f"{email} — обычная учётная запись ({user.role}); используйте отдельный email.")
        else:
            user.role, user.tenant, user.is_active = user_role, tenant, True
            user.save(update_fields=["role", "tenant", "is_active"])

        token = AccessToken.for_user(user)
        token.set_exp(lifetime=timedelta(hours=hours))
        token["scope"] = SUPPORT_SCOPE
        token["token_type_custom"] = role  # для ручной инспекции
        encoded = backend.encode(token.payload)  # подпись служебным ключом

        jti = token.get("jti")
        expires_at = timezone.now() + timedelta(hours=hours)

        self.stdout.write(self.style.SUCCESS("Token issued:"))
        self.stdout.write(f"  email:      {user.email}")
        self.stdout.write(f"  role:       {user.role} (token_type={role})")
        self.stdout.write(f"  tenant:     {tenant.name} ({tenant.id})")
        self.stdout.write(f"  jti:        {jti}")
        self.stdout.write(f"  expires at: {expires_at.isoformat()}")
        self.stdout.write(f"  reason:     {options['reason'] or '—'}")
        self.stdout.write("")
        self.stdout.write(self.style.WARNING("ACCESS TOKEN (передавать по защищённому каналу):"))
        self.stdout.write(encoded)
