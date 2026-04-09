from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin

from .models import BoniteringResult, ReproductionEvent, ShearingRecord


@admin.register(ReproductionEvent)
class ReproductionEventAdmin(SimpleHistoryAdmin):
    list_display = ("animal", "event_type", "offspring_count", "event_date", "is_effective")
    list_filter = ("event_type", "is_effective")


@admin.register(ShearingRecord)
class ShearingRecordAdmin(SimpleHistoryAdmin):
    list_display = ("animal", "wool_weight_kg", "season", "event_date", "is_effective")
    list_filter = ("season", "is_effective")


@admin.register(BoniteringResult)
class BoniteringResultAdmin(SimpleHistoryAdmin):
    list_display = ("animal", "class_code", "event_date", "is_effective")
    list_filter = ("class_code", "is_effective")
