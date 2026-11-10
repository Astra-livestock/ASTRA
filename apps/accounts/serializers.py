from django.contrib.auth import authenticate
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
            raise serializers.ValidationError(f"Неизвестные модули: {', '.join(unknown)}")
        return list(dict.fromkeys(value))


# Роли, которые admin может назначать через API. support/temp_admin выдаются
# только management-командой issue_support_token (§5.3).
ASSIGNABLE_ROLES = [r for r, _ in User.Role.choices if r not in ("support", "temp_admin")]


def _validate_assignable_role(value):
    if value not in ASSIGNABLE_ROLES:
        raise serializers.ValidationError(
            "Роль недоступна для назначения через API."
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
    password = serializers.CharField(write_only=True, min_length=10)

    class Meta:
        model = User
        fields = ["id", "email", "first_name", "last_name", "role", "tenant", "password"]
        read_only_fields = ["id", "tenant"]

    def validate_role(self, value):
        return _validate_assignable_role(value)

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
                    "Слишком много неудачных попыток входа. Повторите через 15 минут.",
                )
            raise serializers.ValidationError("Неверный email или пароль.")
        if not user.is_active:
            raise serializers.ValidationError("Учётная запись деактивирована.")
        attrs["user"] = user
        return attrs


class UserActionLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = UserActionLog
        fields = [
            "id", "user", "action", "object_type", "object_id",
            "ip_address", "is_support", "metadata", "tenant", "timestamp",
        ]
