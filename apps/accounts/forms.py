from django import forms
from django.core.exceptions import ValidationError

from .models import User


class RegistrationForm(forms.Form):
    """Форма заявки на регистрацию. Пользователь создаётся с is_active=False."""

    last_name = forms.CharField(
        max_length=150,
        label="Фамилия",
        error_messages={"required": "Укажите фамилию."},
    )
    first_name = forms.CharField(
        max_length=150,
        label="Имя",
        error_messages={"required": "Укажите имя."},
    )
    email = forms.EmailField(
        label="Email",
        error_messages={"required": "Укажите email."},
    )
    password1 = forms.CharField(
        widget=forms.PasswordInput,
        label="Пароль",
        min_length=10,
        error_messages={
            "required": "Укажите пароль.",
            "min_length": "Пароль должен содержать минимум 10 символов.",
        },
    )
    password2 = forms.CharField(
        widget=forms.PasswordInput,
        label="Повторите пароль",
        error_messages={"required": "Повторите пароль."},
    )

    def clean_email(self):
        email = self.cleaned_data["email"].lower()
        if User.objects.filter(email=email).exists():
            raise ValidationError("Пользователь с таким email уже существует.")
        return email

    def clean(self):
        from django.contrib.auth.password_validation import validate_password

        cleaned = super().clean()
        p1 = cleaned.get("password1")
        p2 = cleaned.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "Пароли не совпадают.")
        elif p1:
            probe = User(email=cleaned.get("email", ""), first_name=cleaned.get("first_name", ""),
                         last_name=cleaned.get("last_name", ""))
            try:
                validate_password(p1, user=probe)
            except ValidationError as exc:
                self.add_error("password1", exc)
        return cleaned


# ---------------------------------------------------------------------------
# Админ-панель хозяйства (.full-review F-M6)
# ---------------------------------------------------------------------------
def _assignable_roles():
    from .serializers import ASSIGNABLE_ROLE_CHOICES

    return ASSIGNABLE_ROLE_CHOICES


class RoleForm(forms.Form):
    """Назначение роли (подтверждение заявки, смена роли). Неизвестная роль — ошибка, а не «viewer» молча."""

    role = forms.ChoiceField(label="Роль", choices=_assignable_roles)


class AdminUserCreateForm(RoleForm):
    """Поля новой учётной записи. Правила (пароль, уникальность email) — в UserCreateSerializer,
    общем для web и API: форма только разбирает ввод."""

    email = forms.EmailField(label="Email")
    password = forms.CharField(label="Пароль", widget=forms.PasswordInput, strip=False)
    first_name = forms.CharField(label="Имя", max_length=150, required=False)
    last_name = forms.CharField(label="Фамилия", max_length=150, required=False)


class UserActionForm(forms.Form):
    action = forms.ChoiceField(choices=[("change_role", ""), ("deactivate", ""), ("activate", "")])
    role = forms.ChoiceField(choices=_assignable_roles, required=False)


class TenantSettingsForm(forms.Form):
    name = forms.CharField(label="Название хозяйства", max_length=255)
    maintenance_mode = forms.BooleanField(label="Режим обслуживания", required=False)


AVAILABLE_MODULES = [
    ("species_mrs", "МРС (овцы, козы)"),
    ("species_cattle_dairy", "КРС молочный"),
    ("species_cattle_beef", "КРС мясной"),
    ("species_equine", "Лошади"),
]


class TenantModulesForm(forms.Form):
    modules = forms.MultipleChoiceField(choices=AVAILABLE_MODULES, required=False)
