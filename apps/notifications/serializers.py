from rest_framework import serializers

from .models import Notification, NotificationRule


class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = [
            "id", "title", "message", "notification_type",
            "is_read", "object_type", "object_id",
            "email_sent", "created_at",
        ]
        read_only_fields = [
            "id", "title", "message", "notification_type",
            "object_type", "object_id", "email_sent", "created_at",
        ]


class NotificationRuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = NotificationRule
        fields = [
            "id", "event_type", "channel", "is_active",
            "target_roles", "created_at",
        ]
        read_only_fields = ["id", "created_at"]
