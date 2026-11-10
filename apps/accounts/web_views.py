import structlog
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render

from apps.accounts.decorators import permission_required
from apps.accounts.services import get_client_ip, log_action

from .forms import RegistrationForm
from .models import Tenant, User

logger = structlog.get_logger(__name__)


def register_view(request):
    """Регистрация: создаёт пользователя с is_active=False. Ждёт подтверждения админа."""
    if request.user.is_authenticated:
        return redirect("dashboard")

    # Самостоятельная регистрация — только при одном хозяйстве на сервере
    # (типовая установка «один сервер на ферму»). Иначе неизвестно, к какому
    # хозяйству привязать заявку (раньше — случайное: Tenant.first(), A-H7).
    tenants = list(Tenant.objects.all()[:2])
    if len(tenants) != 1:
        return render(request, "accounts/register.html", {"registration_closed": True})

    if request.method == "POST":
        form = RegistrationForm(request.POST)
        if form.is_valid():
            tenant = tenants[0]
            user = User.objects.create_user(
                email=form.cleaned_data["email"],
                password=form.cleaned_data["password1"],
                first_name=form.cleaned_data["first_name"],
                last_name=form.cleaned_data["last_name"],
                tenant=tenant,
                is_active=False,
                role="viewer",
            )
            logger.info("registration_request", user_id=str(user.id), email=user.email)

            _notify_admins_about_registration(user)

            return redirect("register_pending")
    else:
        form = RegistrationForm()
    return render(request, "accounts/register.html", {"form": form})


def register_pending_view(request):
    """Страница 'заявка отправлена'."""
    return render(request, "accounts/register_pending.html")


@login_required
@permission_required("user:manage")
def pending_users_view(request):
    """Список заявок на регистрацию (is_active=False) для админа."""
    pending = User.objects.filter(
        is_active=False,
        tenant=request.user.tenant,
    ).order_by("-date_joined")
    return render(request, "accounts/pending_users.html", {"pending_users": pending})


@login_required
@permission_required("user:manage")
def approve_user_view(request, user_id):
    """Подтвердить заявку: назначить роль, активировать пользователя."""
    user = get_object_or_404(User, pk=user_id, is_active=False, tenant=request.user.tenant)

    if request.method == "POST":
        role = request.POST.get("role", "viewer")
        valid_roles = [r[0] for r in User.Role.choices if r[0] not in ("support", "temp_admin")]
        if role not in valid_roles:
            role = "viewer"

        user.role = role
        user.is_active = True
        user.save(update_fields=["role", "is_active", "updated_at"] if hasattr(user, "updated_at") else ["role", "is_active"])

        log_action(
            user=request.user,
            action="user_approved",
            object_type="User",
            object_id=user.id,
            metadata={"approved_email": user.email, "assigned_role": role},
            ip_address=get_client_ip(request),
            user_agent=request.META.get("HTTP_USER_AGENT", ""),
        )

        _notify_user_approved(user)

        logger.info("user_approved", user_id=str(user.id), role=role, by=str(request.user.id))
        messages.success(request, f"Пользователь {user.email} подтверждён с ролью \"{user.get_role_display()}\".")
        return redirect("pending_users")

    return redirect("pending_users")


@login_required
@permission_required("user:manage")
def reject_user_view(request, user_id):
    """Отклонить заявку: удалить неактивного пользователя."""
    user = get_object_or_404(User, pk=user_id, is_active=False, tenant=request.user.tenant)

    if request.method == "POST":
        email = user.email
        log_action(
            user=request.user,
            action="user_rejected",
            object_type="User",
            object_id=user.id,
            metadata={"rejected_email": email},
            ip_address=get_client_ip(request),
            user_agent=request.META.get("HTTP_USER_AGENT", ""),
        )
        user.delete()
        logger.info("user_rejected", email=email, by=str(request.user.id))
        messages.info(request, f"Заявка {email} отклонена.")
        return redirect("pending_users")

    return redirect("pending_users")


# ---------------------------------------------------------------------------
# Встроенная админ-панель: пользователи + настройки
# ---------------------------------------------------------------------------

ASSIGNABLE_ROLES = [
    (r[0], r[1]) for r in User.Role.choices if r[0] not in ("support", "temp_admin")
]

AVAILABLE_MODULES = [
    ("species_mrs", "МРС (овцы, козы)"),
    ("species_cattle_dairy", "КРС молочный"),
    ("species_cattle_beef", "КРС мясной"),
    ("species_equine", "Лошади"),
]


@login_required
@permission_required("user:manage")
def admin_users_view(request):
    """Управление пользователями."""
    users = User.objects.filter(
        tenant=request.user.tenant,
        is_active=True,
    ).order_by("last_name", "first_name")
    return render(request, "accounts/admin_users.html", {
        "users": users,
        "role_choices": ASSIGNABLE_ROLES,
    })


@login_required
@permission_required("user:manage")
def admin_user_create_view(request):
    """Создать пользователя напрямую (минуя регистрацию)."""
    if request.method == "POST":
        email = request.POST.get("email", "").strip().lower()
        password = request.POST.get("password", "")
        role = request.POST.get("role", "viewer")
        first_name = request.POST.get("first_name", "").strip()
        last_name = request.POST.get("last_name", "").strip()

        if not email or not password:
            messages.error(request, "Email и пароль обязательны.")
            return redirect("admin_users")

        # Через UI нельзя выдать служебные роли support/temp_admin —
        # они выдаются только командой issue_support_token (§5.3).
        if role not in {r[0] for r in ASSIGNABLE_ROLES}:
            messages.error(request, "Недопустимая роль.")
            return redirect("admin_users")

        if User.objects.filter(email=email).exists():
            messages.error(request, f"Пользователь {email} уже существует.")
            return redirect("admin_users")

        from django.contrib.auth.password_validation import validate_password
        from django.core.exceptions import ValidationError

        try:
            validate_password(password, user=User(email=email, first_name=first_name, last_name=last_name))
        except ValidationError as exc:
            messages.error(request, "Пароль не принят: " + " ".join(exc.messages))
            return redirect("admin_users")

        user = User.objects.create_user(
            email=email,
            password=password,
            first_name=first_name,
            last_name=last_name,
            role=role,
            tenant=request.user.tenant,
            is_active=True,
        )
        log_action(
            user=request.user,
            action="user_created",
            object_type="User",
            object_id=user.id,
            metadata={"email": email, "role": role},
            ip_address=get_client_ip(request),
            user_agent=request.META.get("HTTP_USER_AGENT", ""),
        )
        messages.success(request, f"Пользователь {email} создан с ролью \"{user.get_role_display()}\".")
    return redirect("admin_users")


@login_required
@permission_required("user:manage")
def admin_user_update_view(request, user_id):
    """Изменить роль / активировать / деактивировать пользователя."""
    user = get_object_or_404(User, pk=user_id, tenant=request.user.tenant)

    if request.method == "POST" and user.pk != request.user.pk:
        action = request.POST.get("action")

        if action == "change_role":
            new_role = request.POST.get("role", user.role)
            valid = [r[0] for r in ASSIGNABLE_ROLES]
            if new_role in valid and new_role != user.role:
                old_role = user.role
                user.role = new_role
                user.save(update_fields=["role"])
                log_action(
                    user=request.user,
                    action="user_role_changed",
                    object_type="User",
                    object_id=user.id,
                    metadata={"old_role": old_role, "new_role": new_role},
                    ip_address=get_client_ip(request),
                    user_agent=request.META.get("HTTP_USER_AGENT", ""),
                )
                messages.success(request, f"Роль {user.email} изменена на \"{user.get_role_display()}\".")

        elif action == "deactivate":
            user.is_active = False
            user.save(update_fields=["is_active"])
            log_action(
                user=request.user,
                action="user_deactivated",
                object_type="User",
                object_id=user.id,
                ip_address=get_client_ip(request),
                user_agent=request.META.get("HTTP_USER_AGENT", ""),
            )
            messages.info(request, f"Пользователь {user.email} деактивирован.")

        elif action == "activate":
            user.is_active = True
            user.save(update_fields=["is_active"])
            log_action(
                user=request.user,
                action="user_activated",
                object_type="User",
                object_id=user.id,
                ip_address=get_client_ip(request),
                user_agent=request.META.get("HTTP_USER_AGENT", ""),
            )
            messages.success(request, f"Пользователь {user.email} активирован.")

    return redirect("admin_users")


@login_required
@permission_required("tenant:settings")
def admin_settings_view(request):
    """Настройки хозяйства."""
    tenant = request.user.tenant

    if request.method == "POST":
        section = request.POST.get("section", "")

        if section == "modules":
            known = {code for code, _ in AVAILABLE_MODULES}
            modules = [m for m in request.POST.getlist("modules") if m in known]
            tenant.species_modules = modules
            tenant.save(update_fields=["species_modules", "updated_at"])
            messages.success(request, "Модули обновлены.")
        else:
            tenant.name = request.POST.get("name", tenant.name).strip()
            tenant.maintenance_mode = request.POST.get("maintenance_mode") == "on"
            tenant.save(update_fields=["name", "maintenance_mode", "updated_at"])
            messages.success(request, "Настройки сохранены.")

        return redirect("admin_settings")

    user_count = User.objects.filter(tenant=tenant, is_active=True).count()
    return render(request, "accounts/admin_settings.html", {
        "tenant": tenant,
        "user_count": user_count,
        "available_modules": AVAILABLE_MODULES,
    })


def _notify_admins_about_registration(new_user):
    """Создать уведомление всем активным админам о новой заявке."""
    try:
        from apps.notifications.models import Notification

        admins = User.objects.filter(
            tenant=new_user.tenant,
            role="admin",
            is_active=True,
        )
        for admin in admins:
            Notification.objects.create(
                user=admin,
                title="Новая заявка на регистрацию",
                message=f"{new_user.last_name} {new_user.first_name} ({new_user.email}) подал заявку на доступ.",
                notification_type="system",
                tenant=admin.tenant,
            )
    except Exception as e:
        logger.warning("notify_admins_failed", error=str(e))


def _notify_user_approved(user):
    """
    Уведомить пользователя об одобрении: in-app уведомление + email через Celery.

    send_email_task принимает только notification_id, поэтому сначала создаём
    Notification, затем ставим задачу отправки письма по её id.
    """
    try:
        from apps.notifications.models import Notification
        from apps.notifications.tasks import send_email_task

        notification = Notification.objects.create(
            user=user,
            title="Заявка одобрена — АСТРА",
            message=(
                f"Здравствуйте, {user.first_name}!\n\n"
                f"Ваша заявка на доступ к системе АСТРА одобрена.\n"
                f"Вам назначена роль: {user.get_role_display()}.\n\n"
                f"Теперь вы можете войти в систему."
            ),
            notification_type="system",
            tenant=user.tenant,
        )
        notification_id = str(notification.id)
        transaction.on_commit(lambda: send_email_task.delay(notification_id))
    except Exception as e:
        logger.warning("notify_user_approved_failed", error=str(e))
