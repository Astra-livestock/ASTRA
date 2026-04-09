from rest_framework import serializers

from .mixins import TenantFilteredSerializerMixin
from .models import (
    Animal,
    AnimalGroupHistory,
    Attachment,
    Breed,
    HousingGroup,
    Location,
    Species,
)


class SpeciesSerializer(serializers.ModelSerializer):
    class Meta:
        model = Species
        fields = ("id", "name", "code")


class BreedSerializer(serializers.ModelSerializer):
    species_name = serializers.CharField(source="species.name", read_only=True)

    class Meta:
        model = Breed
        fields = ("id", "name", "species", "species_name")


class LocationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Location
        fields = ("id", "name", "type", "parent", "tenant")
        read_only_fields = ("tenant",)


class HousingGroupSerializer(TenantFilteredSerializerMixin, serializers.ModelSerializer):
    tenant_filtered_fields = {"location": Location}

    location_name = serializers.CharField(source="location.name", read_only=True)
    species_name = serializers.CharField(source="species.name", read_only=True)
    animal_count = serializers.SerializerMethodField()

    class Meta:
        model = HousingGroup
        fields = ("id", "name", "location", "location_name", "capacity", "species", "species_name", "tenant", "animal_count")
        read_only_fields = ("tenant",)

    def get_animal_count(self, obj):
        return obj.animals.count()


class AnimalListSerializer(serializers.ModelSerializer):
    species_name = serializers.CharField(source="species.name", read_only=True)
    breed_name = serializers.CharField(source="breed.name", read_only=True)
    group_name = serializers.CharField(source="current_group.name", read_only=True, default="")

    class Meta:
        model = Animal
        fields = (
            "id", "inventory_number", "name", "species", "species_name",
            "breed", "breed_name", "sex", "date_of_birth", "status",
            "current_group", "group_name", "last_weight", "rfid_tag",
            "created_at",
        )


class AnimalDetailSerializer(serializers.ModelSerializer):
    species_name = serializers.CharField(source="species.name", read_only=True)
    breed_name = serializers.CharField(source="breed.name", read_only=True)
    group_name = serializers.CharField(source="current_group.name", read_only=True, default="")
    mother_display = serializers.StringRelatedField(source="mother", read_only=True)
    father_display = serializers.StringRelatedField(source="father", read_only=True)

    class Meta:
        model = Animal
        fields = (
            "id", "inventory_number", "name", "species", "species_name",
            "breed", "breed_name", "sex", "date_of_birth",
            "mother", "mother_display", "father", "father_display",
            "current_group", "group_name", "status", "rfid_tag",
            "last_weight", "photo", "custom_fields", "species_data",
            "tenant", "created_at", "updated_at",
        )
        read_only_fields = ("tenant", "created_at", "updated_at", "last_weight")


class AnimalCreateSerializer(TenantFilteredSerializerMixin, serializers.ModelSerializer):
    tenant_filtered_fields = {
        "mother": Animal,
        "father": Animal,
        "current_group": HousingGroup,
    }

    class Meta:
        model = Animal
        fields = (
            "inventory_number", "name", "species", "breed", "sex",
            "date_of_birth", "mother", "father", "current_group",
            "status", "rfid_tag", "photo", "custom_fields", "species_data",
        )


class AnimalGroupHistorySerializer(serializers.ModelSerializer):
    animal_display = serializers.StringRelatedField(source="animal", read_only=True)
    from_group_name = serializers.CharField(source="from_group.name", read_only=True, default="")
    to_group_name = serializers.CharField(source="to_group.name", read_only=True)

    class Meta:
        model = AnimalGroupHistory
        fields = (
            "id", "animal", "animal_display",
            "from_group", "from_group_name",
            "to_group", "to_group_name",
            "moved_at", "moved_by",
        )
        read_only_fields = ("moved_at", "moved_by", "tenant")


class AttachmentSerializer(TenantFilteredSerializerMixin, serializers.ModelSerializer):
    tenant_filtered_fields = {"animal": Animal}

    class Meta:
        model = Attachment
        fields = ("id", "animal", "vet_action", "weighing", "file", "description", "uploaded_by", "created_at")
        read_only_fields = ("uploaded_by", "created_at", "tenant")
