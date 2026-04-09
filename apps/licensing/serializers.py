from rest_framework import serializers

from .models import License


class LicenseSerializer(serializers.ModelSerializer):
    is_expired = serializers.BooleanField(read_only=True)
    is_valid = serializers.BooleanField(read_only=True)

    class Meta:
        model = License
        fields = [
            "id", "tenant", "tier", "features",
            "is_active", "expires_at", "is_expired", "is_valid",
            "last_checked_at", "min_version", "created_at",
        ]
