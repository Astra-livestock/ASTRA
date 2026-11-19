from django.utils.translation import gettext
from rest_framework import serializers

from .mixins import TenantFilteredSerializerMixin
from .models import (
    Animal,
    AnimalGroupHistory,
    AnimalIdentifier,
    Attachment,
    Breed,
    HousingGroup,
    Location,
    Species,
)


class SpeciesSerializer(serializers.ModelSerializer):
    class Meta:
        model = Species
        fields = ("id", "name", "name_en", "code")


class BreedSerializer(serializers.ModelSerializer):
    species_name = serializers.CharField(source="species.label", read_only=True)

    class Meta:
        model = Breed
        fields = ("id", "name", "name_en", "species", "species_name")

    def validate(self, attrs):
        attrs = super().validate(attrs)
        name = " ".join(str(attrs.get("name", getattr(self.instance, "name", ""))).split())
        species = attrs.get("species", getattr(self.instance, "species", None))
        qs = Breed.objects.filter(species=species, name__iexact=name)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError({"name": gettext("Такая порода уже есть.")})
        attrs["name"] = name
        return attrs


class LocationSerializer(TenantFilteredSerializerMixin, serializers.ModelSerializer):
    class Meta:
        model = Location
        fields = ("id", "name", "type", "parent", "tenant")
        read_only_fields = ("tenant",)


class HousingGroupSerializer(TenantFilteredSerializerMixin, serializers.ModelSerializer):
    tenant_filtered_fields = {"location": Location}

    location_name = serializers.CharField(source="location.name", read_only=True)
    species_name = serializers.CharField(source="species.label", read_only=True)
    animal_count = serializers.SerializerMethodField()

    class Meta:
        model = HousingGroup
        fields = ("id", "name", "location", "location_name", "capacity", "species", "species_name", "tenant", "animal_count")
        read_only_fields = ("tenant",)

    def get_animal_count(self, obj) -> int:
        # animals_total — аннотация в queryset (без N+1); иначе — запрос
        total = getattr(obj, "animals_total", None)
        if total is not None:
            return total
        from .services import group_animals

        return group_animals(obj).count()


class AnimalListSerializer(serializers.ModelSerializer):
    species_name = serializers.CharField(source="species.label", read_only=True)
    breed_name = serializers.CharField(source="breed.label", read_only=True)
    group_name = serializers.CharField(source="current_group.name", read_only=True, default="")

    class Meta:
        model = Animal
        fields = (
            "id", "inventory_number", "name", "species", "species_name",
            "breed", "breed_name", "sex", "date_of_birth", "status",
            "current_group", "group_name", "last_weight", "rfid_tag",
            "created_at",
        )


class AnimalWriteValidationMixin:
    """
    Общие проверки записи животного для API (аналог AnimalForm в web):
    уникальность в пределах хозяйства и правила состояния.

    ``status=culled`` оформляется только событием выбраковки (CullingDecision),
    иначе EffectiveStateService откатит его при первом же пересчёте.
    """

    def _tenant(self):
        request = self.context.get("request")
        return getattr(getattr(request, "user", None), "tenant", None)

    def _others(self):
        qs = Animal.objects.filter(tenant=self._tenant())
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        return qs

    def validate_inventory_number(self, value):
        if self._others().filter(inventory_number=value).exists():
            raise serializers.ValidationError(gettext("Животное с таким инвентарным номером уже есть в хозяйстве."))
        return value

    def validate_rfid_tag(self, value):
        if value and self._others().filter(rfid_tag=value).exists():
            raise serializers.ValidationError(gettext("Животное с такой RFID-меткой уже есть в хозяйстве."))
        return value

    def validate_species(self, value):
        from apps.licensing.services import allowed_species_codes

        tenant = self._tenant()
        codes = allowed_species_codes(tenant) if tenant else None
        if codes is not None and value.code not in codes:
            raise serializers.ValidationError(gettext("Модуль этого вида не подключён для хозяйства."))
        return value

    def validate_status(self, value):
        current = getattr(self.instance, "status", None)
        if value == Animal.Status.CULLED and current != Animal.Status.CULLED:
            raise serializers.ValidationError(
                gettext("Выбраковка оформляется событием выбраковки (POST /api/cullings/), а не сменой статуса."),
            )
        if current == Animal.Status.CULLED and value != Animal.Status.CULLED:
            raise serializers.ValidationError(
                gettext("Чтобы вернуть животное, отмените событие выбраковки (POST /api/cullings/{id}/cancel/)."),
            )
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        for parent in ("mother", "father"):
            obj = attrs.get(parent)
            if obj is not None and self.instance is not None and obj.pk == self.instance.pk:
                raise serializers.ValidationError({parent: gettext("Животное не может быть родителем самому себе.")})
        return attrs


class AnimalDetailSerializer(AnimalWriteValidationMixin, TenantFilteredSerializerMixin, serializers.ModelSerializer):
    species_name = serializers.CharField(source="species.label", read_only=True)
    breed_name = serializers.CharField(source="breed.label", read_only=True)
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
        # current_group меняется только событием перемещения (TransferRecord)
        read_only_fields = ("tenant", "created_at", "updated_at", "last_weight", "current_group")


class AnimalCreateSerializer(AnimalWriteValidationMixin, TenantFilteredSerializerMixin, serializers.ModelSerializer):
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


class AnimalIdentifierSerializer(TenantFilteredSerializerMixin, serializers.ModelSerializer):
    animal_display = serializers.StringRelatedField(source="animal", read_only=True)
    identifier_type_display = serializers.CharField(
        source="get_identifier_type_display", read_only=True,
    )
    tenant_filtered_fields = {"animal": Animal}

    class Meta:
        model = AnimalIdentifier
        fields = (
            "id", "animal", "animal_display", "identifier_type",
            "identifier_type_display", "value", "is_primary", "is_active",
            "applied_at", "removed_at", "location_on_body",
            "herriot_synced", "created_at",
        )
        read_only_fields = ("created_at", "tenant")
        # Автовалидаторы ограничений отключены: уникальность значения проверяет
        # validate(), а «один основной» обеспечивает AnimalIdentifier.save()
        validators: list = []

    def validate(self, attrs):
        attrs = super().validate(attrs)
        request = self.context.get("request")
        tenant = getattr(getattr(request, "user", None), "tenant", None)
        id_type = attrs.get("identifier_type", getattr(self.instance, "identifier_type", None))
        value = attrs.get("value", getattr(self.instance, "value", None))
        qs = AnimalIdentifier.objects.filter(tenant=tenant, identifier_type=id_type, value=value)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError({"value": gettext("Такой идентификатор уже зарегистрирован в хозяйстве.")})
        return attrs


class AttachmentSerializer(TenantFilteredSerializerMixin, serializers.ModelSerializer):
    tenant_filtered_fields = {
        "animal": Animal,
        "vet_action": "veterinary.VeterinaryAction",
        "weighing": "events.WeighingRecord",
    }

    class Meta:
        model = Attachment
        fields = ("id", "animal", "vet_action", "weighing", "file", "description", "uploaded_by", "created_at")
        read_only_fields = ("uploaded_by", "created_at", "tenant")
