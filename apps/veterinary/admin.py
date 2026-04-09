from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin

from .models import VetDrug, VeterinaryAction, VetSchedule


@admin.register(VeterinaryAction)
class VeterinaryActionAdmin(SimpleHistoryAdmin):
    list_display = ("animal", "action_type", "event_date", "drug", "is_effective", "tenant")
    list_filter = ("action_type", "is_effective", "event_date")
    search_fields = ("animal__inventory_number", "animal__name", "diagnosis")
    raw_id_fields = ("animal", "drug", "recorded_by", "correction_of", "cancels")


@admin.register(VetDrug)
class VetDrugAdmin(admin.ModelAdmin):
    list_display = ("name", "active_ingredient", "manufacturer", "is_active", "tenant")
    list_filter = ("is_active",)
    search_fields = ("name", "active_ingredient")


@admin.register(VetSchedule)
class VetScheduleAdmin(admin.ModelAdmin):
    list_display = ("action_type", "animal", "housing_group", "scheduled_date", "status", "tenant")
    list_filter = ("status", "action_type", "scheduled_date")
    raw_id_fields = ("animal", "housing_group", "drug", "completed_action")
