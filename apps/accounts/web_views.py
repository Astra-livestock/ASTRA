import structlog
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext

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
    # хозяйству привязать заявку (раньше — случайное: Tenant.first()).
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
        from .forms import RoleForm

        form = RoleForm(request.POST)
        if not form.is_valid():
            messages.error(request, gettext("Выберите роль из списка."))
            return redirect("pending_users")
        role = form.cleaned_data["role"]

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
        messages.success(request, gettext('Пользователь {email} подтверждён с ролью "{get_role_display}".').format(email=user.email, get_role_display=user.get_role_display()))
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
        messages.info(request, gettext('Заявка {email} отклонена.').format(email=email))
        return redirect("pending_users")

    return redirect("pending_users")


# ---------------------------------------------------------------------------
# Встроенная админ-панель: пользователи + настройки
# ---------------------------------------------------------------------------

from .forms import AVAILABLE_MODULES  # noqa: E402
from .serializers import ASSIGNABLE_ROLE_CHOICES as ASSIGNABLE_ROLES  # noqa: E402 — единый источник


def _form_errors_to_messages(request, errors):
    for field_errors in errors.values():
        for err in field_errors if isinstance(field_errors, list) else [field_errors]:
            messages.error(request, str(err))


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
        from .forms import AdminUserCreateForm
        from .serializers import UserCreateSerializer

        form = AdminUserCreateForm(request.POST)
        if not form.is_valid():
            _form_errors_to_messages(request, form.errors)
            return redirect("admin_users")
        serializer = UserCreateSerializer(data=form.cleaned_data)
        if not serializer.is_valid():
            _form_errors_to_messages(request, serializer.errors)
            return redirect("admin_users")
        user = serializer.save(tenant=request.user.tenant, is_active=True)
        log_action(
            user=request.user,
            action="user_created",
            object_type="User",
            object_id=user.id,
            metadata={"email": user.email, "role": user.role},
            ip_address=get_client_ip(request),
            user_agent=request.META.get("HTTP_USER_AGENT", ""),
        )
        messages.success(request, gettext('Пользователь {email} создан с ролью «{get_role_display}».').format(email=user.email, get_role_display=user.get_role_display()))
    return redirect("admin_users")


@login_required
@permission_required("user:manage")
def admin_user_update_view(request, user_id):
    """Изменить роль / активировать / деактивировать пользователя."""
    user = get_object_or_404(User, pk=user_id, tenant=request.user.tenant)

    if request.method == "POST" and user.pk != request.user.pk:
        from .forms import UserActionForm

        form = UserActionForm(request.POST)
        if not form.is_valid():
            messages.error(request, gettext("Некорректное действие или роль."))
            return redirect("admin_users")
        action = form.cleaned_data["action"]

        if action == "change_role":
            new_role = form.cleaned_data["role"] or user.role
            if new_role != user.role:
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
                messages.success(request, gettext('Роль {email} изменена на "{get_role_display}".').format(email=user.email, get_role_display=user.get_role_display()))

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
            messages.info(request, gettext('Пользователь {email} деактивирован.').format(email=user.email))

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
            messages.success(request, gettext('Пользователь {email} активирован.').format(email=user.email))

    return redirect("admin_users")


@login_required
@permission_required("tenant:settings")
def admin_settings_view(request):
    """Настройки хозяйства."""
    tenant = request.user.tenant

    if request.method == "POST":
        from .forms import TenantModulesForm, TenantSettingsForm

        if request.POST.get("section") == "modules":
            form = TenantModulesForm(request.POST)
            if form.is_valid():
                tenant.species_modules = form.cleaned_data["modules"]
                tenant.save(update_fields=["species_modules", "updated_at"])
                messages.success(request, gettext("Модули обновлены."))
            else:
                _form_errors_to_messages(request, form.errors)
        else:
            form = TenantSettingsForm(request.POST)
            if form.is_valid():
                tenant.name = form.cleaned_data["name"]
                tenant.maintenance_mode = form.cleaned_data["maintenance_mode"]
                tenant.require_independent_count_review = form.cleaned_data["require_independent_count_review"]
                tenant.save(update_fields=[
                    "name", "maintenance_mode", "require_independent_count_review", "updated_at",
                ])
                messages.success(request, gettext("Настройки сохранены."))
            else:
                _form_errors_to_messages(request, form.errors)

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
        from apps.notifications.services import create_notification

        admins = User.objects.filter(
            tenant=new_user.tenant,
            role="admin",
            is_active=True,
        )
        for admin in admins:
            create_notification(
                user=admin,
                title=lambda: gettext("Новая заявка на регистрацию"),
                message=lambda: gettext("{name} ({email}) просит доступ к системе.").format(
                    name=f"{new_user.last_name} {new_user.first_name}".strip() or new_user.email,
                    email=new_user.email),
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
        from apps.core.i18n import bilingual
        from apps.notifications.models import Notification
        from apps.notifications.tasks import send_email_task

        title_ru, title_en = bilingual(lambda: gettext("Заявка одобрена — АСТРА"))
        message_ru, message_en = bilingual(lambda: gettext(
            "Здравствуйте, {first_name}!\n\nВаша заявка на доступ к системе АСТРА одобрена.\n"
            "Вам назначена роль: {role}.\n\nТеперь вы можете войти в систему.",
        ).format(first_name=user.first_name or user.email, role=user.get_role_display()))
        notification = Notification.objects.create(
            user=user, title=title_ru, title_en=title_en, message=message_ru, message_en=message_en,
            notification_type="system", tenant=user.tenant,
        )
        notification_id = str(notification.id)
        transaction.on_commit(lambda: send_email_task.delay(notification_id))
    except Exception as e:
        logger.warning("notify_user_approved_failed", error=str(e))
