from django.utils.translation import gettext
from rest_framework import serializers

from apps.core.mixins import TenantFilteredSerializerMixin
from apps.core.models import Animal, HousingGroup

from .models import VetDrug, VeterinaryAction, VetSchedule


class VetDrugSerializer(serializers.ModelSerializer):
    class Meta:
        model = VetDrug
        fields = [
            "id", "name", "active_ingredient", "manufacturer",
            "withdrawal_period_meat_days", "withdrawal_period_milk_days",
            "storage_conditions", "is_active", "created_at",
        ]
        read_only_fields = ["id", "created_at"]

    def validate_name(self, value):
        tenant = self.context["request"].user.tenant
        qs = VetDrug.objects.filter(tenant=tenant, name=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError(gettext("Препарат с таким названием уже существует."))
        return value


class VeterinaryActionSerializer(TenantFilteredSerializerMixin, serializers.ModelSerializer):
    tenant_filtered_fields = {"animal": Animal, "drug": VetDrug}

    drug_name = serializers.CharField(source="drug.name", read_only=True, default="")
    animal_display = serializers.StringRelatedField(source="animal", read_only=True)
    recorded_by_name = serializers.StringRelatedField(source="recorded_by", read_only=True)

    class Meta:
        model = VeterinaryAction
        fields = [
            "id", "animal", "animal_display", "event_date", "action_type",
            "drug", "drug_name", "dose", "diagnosis", "result",
            "body_temperature", "next_scheduled_date",
            "comment", "recorded_by", "recorded_by_name",
            "is_effective", "correction_of", "cancels", "superseded_by",
            "reason_code", "correction_note", "corrected_by", "corrected_at",
            "created_at",
        ]
        read_only_fields = [
            "id", "recorded_by", "is_effective", "superseded_by",
            "corrected_by", "corrected_at", "created_at",
            # только через POST /{id}/correct/ и /{id}/cancel/
            "correction_of", "cancels",
        ]


class VetScheduleSerializer(TenantFilteredSerializerMixin, serializers.ModelSerializer):
    tenant_filtered_fields = {"animal": Animal, "housing_group": HousingGroup, "drug": VetDrug}

    animal_display = serializers.StringRelatedField(source="animal", read_only=True)
    group_display = serializers.StringRelatedField(source="housing_group", read_only=True)

    class Meta:
        model = VetSchedule
        fields = [
            "id", "animal", "animal_display", "housing_group", "group_display",
            "action_type", "drug", "scheduled_date", "status",
            "completed_action", "note", "created_by",
            "created_at", "updated_at",
        ]
        read_only_fields = ["id", "created_by", "created_at", "updated_at"]

    def validate(self, attrs):
        attrs = super().validate(attrs)
        status = attrs.get("status", getattr(self.instance, "status", VetSchedule.Status.PLANNED))
        action = attrs.get("completed_action", getattr(self.instance, "completed_action", None))
        if status == VetSchedule.Status.COMPLETED and action is None:
            raise serializers.ValidationError(
                {"completed_action": gettext("Выполненный план должен ссылаться на ветеринарное действие.")},
            )
        if not (attrs.get("animal") or attrs.get("housing_group")
                or getattr(self.instance, "animal_id", None) or getattr(self.instance, "housing_group_id", None)):
            raise serializers.ValidationError(gettext("Укажите животное или группу."))
        return attrs
