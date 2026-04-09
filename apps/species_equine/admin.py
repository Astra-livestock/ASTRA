from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin

from .models import EquinePassport, HoofCareRecord, TrainingRecord


@admin.register(EquinePassport)
class EquinePassportAdmin(admin.ModelAdmin):
    list_display = ("animal", "fei_id", "microchip", "color")
    search_fields = ("animal__inventory_number", "fei_id", "microchip")


@admin.register(HoofCareRecord)
class HoofCareRecordAdmin(SimpleHistoryAdmin):
    list_display = ("animal", "treatment_type", "farrier", "event_date", "is_effective")


@admin.register(TrainingRecord)
class TrainingRecordAdmin(SimpleHistoryAdmin):
    list_display = ("animal", "discipline", "session_duration_min", "intensity", "event_date")
    list_filter = ("discipline", "intensity")
