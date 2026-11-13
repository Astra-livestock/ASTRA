from django.utils.translation import gettext
from rest_framework import serializers

from apps.core.mixins import TenantFilteredSerializerMixin
from apps.core.models import Animal, HousingGroup

from .models import CullingDecision, TransferRecord, WeighingRecord


class WeighingRecordSerializer(TenantFilteredSerializerMixin, serializers.ModelSerializer):
    animal_display = serializers.StringRelatedField(source="animal", read_only=True)
    tenant_filtered_fields = {"animal": Animal}

    class Meta:
        model = WeighingRecord
        fields = (
            "id", "animal", "animal_display", "event_date", "weight",
            "comment", "recorded_by", "is_effective",
            "correction_of", "cancels", "reason_code", "correction_note",
            "created_at",
        )
        # correction_of/cancels — только через POST /{id}/correct/ и /{id}/cancel/
        read_only_fields = (
            "recorded_by", "is_effective", "created_at", "tenant", "correction_of", "cancels",
        )


class TransferRecordSerializer(TenantFilteredSerializerMixin, serializers.ModelSerializer):
    animal_display = serializers.StringRelatedField(source="animal", read_only=True)
    from_group_name = serializers.CharField(source="from_group.name", read_only=True, default="")
    to_group_name = serializers.CharField(source="to_group.name", read_only=True)
    tenant_filtered_fields = {"animal": Animal, "to_group": HousingGroup, "from_group": HousingGroup}

    class Meta:
        model = TransferRecord
        fields = (
            "id", "animal", "animal_display", "event_date",
            "from_group", "from_group_name", "to_group", "to_group_name",
            "comment", "recorded_by", "is_effective",
            "correction_of", "cancels", "reason_code", "correction_note",
            "created_at",
        )
        # correction_of/cancels — только через POST /{id}/correct/ и /{id}/cancel/
        read_only_fields = (
            "recorded_by", "is_effective", "created_at", "tenant", "correction_of", "cancels",
        )

    def validate(self, attrs):
        attrs = super().validate(attrs)
        # «Откуда» по умолчанию — текущая группа животного (как в web-форме)
        if not attrs.get("from_group") and attrs.get("animal") is not None:
            attrs["from_group"] = attrs["animal"].current_group
        if attrs.get("from_group") and attrs.get("to_group") and attrs["from_group"] == attrs["to_group"]:
            raise serializers.ValidationError({"to_group": gettext("Животное уже в этой группе.")})
        return attrs


class CullingDecisionSerializer(TenantFilteredSerializerMixin, serializers.ModelSerializer):
    animal_display = serializers.StringRelatedField(source="animal", read_only=True)
    tenant_filtered_fields = {"animal": Animal}

    class Meta:
        model = CullingDecision
        fields = (
            "id", "animal", "animal_display", "event_date",
            "reason", "details", "comment", "recorded_by", "is_effective",
            "correction_of", "cancels", "reason_code", "correction_note",
            "created_at",
        )
        # correction_of/cancels — только через POST /{id}/correct/ и /{id}/cancel/
        read_only_fields = (
            "recorded_by", "is_effective", "created_at", "tenant", "correction_of", "cancels",
        )
