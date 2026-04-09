from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin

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


@admin.register(Species)
class SpeciesAdmin(admin.ModelAdmin):
    list_display = ("name", "code")
    search_fields = ("name", "code")


@admin.register(Breed)
class BreedAdmin(admin.ModelAdmin):
    list_display = ("name", "species")
    list_filter = ("species",)
    search_fields = ("name",)


@admin.register(Location)
class LocationAdmin(admin.ModelAdmin):
    list_display = ("name", "type", "parent", "tenant")
    list_filter = ("type", "tenant")
    search_fields = ("name",)


@admin.register(HousingGroup)
class HousingGroupAdmin(admin.ModelAdmin):
    list_display = ("name", "location", "species", "capacity", "tenant")
    list_filter = ("species", "tenant")
    search_fields = ("name",)


@admin.register(Animal)
class AnimalAdmin(SimpleHistoryAdmin):
    list_display = ("inventory_number", "name", "species", "breed", "sex", "status", "tenant")
    list_filter = ("species", "status", "sex", "tenant")
    search_fields = ("inventory_number", "name", "rfid_tag")
    readonly_fields = ("id", "created_at", "updated_at")


@admin.register(AnimalGroupHistory)
class AnimalGroupHistoryAdmin(admin.ModelAdmin):
    list_display = ("animal", "from_group", "to_group", "moved_at", "moved_by")
    readonly_fields = ("id", "animal", "from_group", "to_group", "moved_at", "moved_by", "tenant")

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AnimalIdentifier)
class AnimalIdentifierAdmin(admin.ModelAdmin):
    list_display = ("value", "identifier_type", "animal", "is_primary", "is_active", "applied_at")
    list_filter = ("identifier_type", "is_active", "is_primary", "tenant")
    search_fields = ("value", "animal__inventory_number", "animal__name")
    readonly_fields = ("id", "created_at")


@admin.register(Attachment)
class AttachmentAdmin(admin.ModelAdmin):
    list_display = ("description", "animal", "uploaded_by", "created_at")
    list_filter = ("tenant",)
