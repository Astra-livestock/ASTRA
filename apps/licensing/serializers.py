from rest_framework import serializers

from .models import License


class LicenseSerializer(serializers.ModelSerializer):
    is_expired = serializers.BooleanField(read_only=True)
    # Имя поля совпадает с методом Serializer.is_valid(): DRF убирает объявленные
    # поля из атрибутов класса (SerializerMetaclass), поэтому метод не затирается.
    is_valid = serializers.BooleanField(read_only=True)  # type: ignore[assignment]

    class Meta:
        model = License
        fields = [
            "id", "tenant", "tier", "features",
            "is_active", "expires_at", "is_expired", "is_valid",
            "last_checked_at", "min_version", "created_at",
        ]
