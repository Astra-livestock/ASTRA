from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext, gettext_lazy

from .models import User


class RegistrationForm(forms.Form):
    """Форма заявки на регистрацию. Пользователь создаётся с is_active=False."""

    last_name = forms.CharField(
        max_length=150,
        label=gettext_lazy("Фамилия"),
        error_messages={"required": gettext_lazy("Укажите фамилию.")},
    )
    first_name = forms.CharField(
        max_length=150,
        label=gettext_lazy("Имя"),
        error_messages={"required": gettext_lazy("Укажите имя.")},
    )
    email = forms.EmailField(
        label="Email",
        error_messages={"required": gettext_lazy("Укажите email.")},
    )
    password1 = forms.CharField(
        widget=forms.PasswordInput,
        label=gettext_lazy("Пароль"),
        min_length=10,
        error_messages={
            "required": gettext_lazy("Укажите пароль."),
            "min_length": gettext_lazy("Пароль должен содержать минимум 10 символов."),
        },
    )
    password2 = forms.CharField(
        widget=forms.PasswordInput,
        label=gettext_lazy("Повторите пароль"),
        error_messages={"required": gettext_lazy("Повторите пароль.")},
    )

    def clean_email(self):
        email = self.cleaned_data["email"].lower()
        if User.objects.filter(email=email).exists():
            raise ValidationError(gettext("Пользователь с таким email уже существует."))
        return email

    def clean(self):
        from django.contrib.auth.password_validation import validate_password

        cleaned = super().clean()
        p1 = cleaned.get("password1")
        p2 = cleaned.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", gettext("Пароли не совпадают."))
        elif p1:
            probe = User(email=cleaned.get("email", ""), first_name=cleaned.get("first_name", ""),
                         last_name=cleaned.get("last_name", ""))
            try:
                validate_password(p1, user=probe)
            except ValidationError as exc:
                self.add_error("password1", exc)
        return cleaned


# ---------------------------------------------------------------------------
# Админ-панель хозяйства
# ---------------------------------------------------------------------------
def _assignable_roles():
    from .serializers import ASSIGNABLE_ROLE_CHOICES

    return ASSIGNABLE_ROLE_CHOICES


class RoleForm(forms.Form):
    """Назначение роли (подтверждение заявки, смена роли). Неизвестная роль — ошибка, а не «viewer» молча."""

    role = forms.ChoiceField(label=gettext_lazy("Роль"), choices=_assignable_roles)


class AdminUserCreateForm(RoleForm):
    """Поля новой учётной записи. Правила (пароль, уникальность email) — в UserCreateSerializer,
    общем для web и API: форма только разбирает ввод."""

    email = forms.EmailField(label="Email")
    password = forms.CharField(label=gettext_lazy("Пароль"), widget=forms.PasswordInput, strip=False)
    first_name = forms.CharField(label=gettext_lazy("Имя"), max_length=150, required=False)
    last_name = forms.CharField(label=gettext_lazy("Фамилия"), max_length=150, required=False)


class UserActionForm(forms.Form):
    action = forms.ChoiceField(choices=[("change_role", ""), ("deactivate", ""), ("activate", "")])
    role = forms.ChoiceField(choices=_assignable_roles, required=False)


class TenantSettingsForm(forms.Form):
    name = forms.CharField(label=gettext_lazy("Название хозяйства"), max_length=255)
    maintenance_mode = forms.BooleanField(label=gettext_lazy("Режим обслуживания"), required=False)
    require_independent_count_review = forms.BooleanField(
        label=gettext_lazy("Подсчёт камерой проверяет другой сотрудник"), required=False,
    )


AVAILABLE_MODULES = [
    ("species_mrs", gettext_lazy("МРС (овцы, козы)")),
    ("species_cattle_dairy", gettext_lazy("КРС молочный")),
    ("species_cattle_beef", gettext_lazy("КРС мясной")),
    ("species_equine", gettext_lazy("Лошади")),
]


class TenantModulesForm(forms.Form):
    modules = forms.MultipleChoiceField(choices=AVAILABLE_MODULES, required=False)
