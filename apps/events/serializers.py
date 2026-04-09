from rest_framework import serializers

from .models import CullingDecision, TransferRecord, WeighingRecord


class WeighingRecordSerializer(serializers.ModelSerializer):
    animal_display = serializers.StringRelatedField(source="animal", read_only=True)

    class Meta:
        model = WeighingRecord
        fields = (
            "id", "animal", "animal_display", "event_date", "weight",
            "comment", "recorded_by", "is_effective",
            "correction_of", "cancels", "reason_code", "correction_note",
            "created_at",
        )
        read_only_fields = ("recorded_by", "is_effective", "created_at", "tenant")


class TransferRecordSerializer(serializers.ModelSerializer):
    animal_display = serializers.StringRelatedField(source="animal", read_only=True)
    from_group_name = serializers.CharField(source="from_group.name", read_only=True, default="")
    to_group_name = serializers.CharField(source="to_group.name", read_only=True)

    class Meta:
        model = TransferRecord
        fields = (
            "id", "animal", "animal_display", "event_date",
            "from_group", "from_group_name", "to_group", "to_group_name",
            "comment", "recorded_by", "is_effective",
            "correction_of", "cancels", "reason_code", "correction_note",
            "created_at",
        )
        read_only_fields = ("recorded_by", "is_effective", "created_at", "tenant")


class CullingDecisionSerializer(serializers.ModelSerializer):
    animal_display = serializers.StringRelatedField(source="animal", read_only=True)

    class Meta:
        model = CullingDecision
        fields = (
            "id", "animal", "animal_display", "event_date",
            "reason", "details", "comment", "recorded_by", "is_effective",
            "correction_of", "cancels", "reason_code", "correction_note",
            "created_at",
        )
        read_only_fields = ("recorded_by", "is_effective", "created_at", "tenant")
