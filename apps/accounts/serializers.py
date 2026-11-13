from django.contrib.auth import authenticate
from django.utils.translation import gettext
from rest_framework import serializers

from .models import Tenant, User, UserActionLog


class TenantSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tenant
        fields = ["id", "name", "species_modules", "is_active", "maintenance_mode", "created_at"]
        # is_active хозяйства меняет только вендор (админка Django), не admin хозяйства
        read_only_fields = ["id", "created_at", "is_active"]

    def validate_species_modules(self, value):
        from apps.accounts.web_views import AVAILABLE_MODULES

        known = {code for code, _ in AVAILABLE_MODULES}
        unknown = sorted(set(value or []) - known)
        if unknown:
            raise serializers.ValidationError(gettext('Неизвестные модули: {join}').format(join=', '.join(unknown)))
        return list(dict.fromkeys(value))


# Роли, которые admin может назначать через API. support/temp_admin выдаются
# только management-командой issue_support_token (§5.3).
ASSIGNABLE_ROLES = [r for r, _ in User.Role.choices if r not in ("support", "temp_admin")]
# То же с подписями — для web-панели (единый источник, M-14)
ASSIGNABLE_ROLE_CHOICES = [(r, label) for r, label in User.Role.choices if r in ASSIGNABLE_ROLES]


def _validate_assignable_role(value):
    if value not in ASSIGNABLE_ROLES:
        raise serializers.ValidationError(
            gettext("Роль недоступна для назначения через API.")
        )
    return value


class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = [
            "id", "email", "first_name", "last_name",
            "role", "tenant", "is_active", "date_joined", "last_login",
        ]
        # tenant read-only: admin не может перенести пользователя в чужое хозяйство.
        read_only_fields = ["id", "tenant", "date_joined", "last_login"]

    def validate_role(self, value):
        return _validate_assignable_role(value)


class UserCreateSerializer(serializers.ModelSerializer):
    """
    Создание пользователя администратором хозяйства — ОДИН путь для API и
    web-панели (раньше правила расходились — .full-review M-14).
    """

    password = serializers.CharField(write_only=True)

    class Meta:
        model = User
        fields = ["id", "email", "first_name", "last_name", "role", "tenant", "password"]
        read_only_fields = ["id", "tenant"]

    def validate_email(self, value):
        value = value.strip().lower()
        if User.objects.filter(email=value).exists():
            raise serializers.ValidationError(gettext("Пользователь с таким email уже существует."))
        return value

    def validate_role(self, value):
        return _validate_assignable_role(value)

    def validate(self, attrs):
        from django.contrib.auth.password_validation import validate_password
        from django.core.exceptions import ValidationError as DjangoValidationError

        attrs = super().validate(attrs)
        probe = User(email=attrs.get("email", ""), first_name=attrs.get("first_name", ""),
                     last_name=attrs.get("last_name", ""))
        try:
            validate_password(attrs["password"], user=probe)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": list(exc.messages)}) from exc
        return attrs

    def create(self, validated_data):
        password = validated_data.pop("password")
        user = User(**validated_data)
        user.set_password(password)
        user.save()
        return user


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField()

    def validate(self, attrs):
        request = self.context.get("request")
        user = authenticate(request, email=attrs["email"], password=attrs["password"])
        if not user:
            if getattr(request, "_login_locked", False):
                raise serializers.ValidationError(
                    gettext("Слишком много неудачных попыток входа. Повторите через 15 минут."),
                )
            raise serializers.ValidationError(gettext("Неверный email или пароль."))
        if not user.is_active:
            raise serializers.ValidationError(gettext("Учётная запись деактивирована."))
        attrs["user"] = user
        return attrs


class UserActionLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = UserActionLog
        fields = [
            "id", "user", "action", "object_type", "object_id",
            "ip_address", "is_support", "metadata", "tenant", "timestamp",
        ]
