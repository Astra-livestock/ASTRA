from rest_framework import serializers

from .models import OutboxEvent, SyncConflictLog, SyncLog


class OutboxEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = OutboxEvent
        fields = [
            "id", "idempotency_key", "event_type", "payload",
            "status", "attempts", "max_attempts", "next_retry_at",
            "sent_at", "error", "created_at",
        ]
        read_only_fields = fields


class SyncLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = SyncLog
        fields = [
            "id", "direction", "system", "event_type", "entity_type",
            "entity_id", "status", "details", "error", "created_at",
        ]
        read_only_fields = fields


class SyncConflictLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = SyncConflictLog
        fields = [
            "id", "entity_type", "entity_id", "field",
            "local_value", "remote_value", "requires_operator",
            "resolved_at", "resolved_by", "resolution", "created_at",
        ]
        read_only_fields = [
            "id", "entity_type", "entity_id", "field",
            "local_value", "remote_value", "requires_operator", "created_at",
        ]
