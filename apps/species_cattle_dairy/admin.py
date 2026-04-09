from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin

from .models import InseminationRecord, LactationCurve, MilkRecord


@admin.register(MilkRecord)
class MilkRecordAdmin(SimpleHistoryAdmin):
    list_display = ("animal", "yield_total", "fat_pct", "event_date", "is_effective")
    list_filter = ("is_effective",)


@admin.register(LactationCurve)
class LactationCurveAdmin(admin.ModelAdmin):
    list_display = ("animal", "lactation_number", "peak_yield", "days_in_milk")


@admin.register(InseminationRecord)
class InseminationRecordAdmin(SimpleHistoryAdmin):
    list_display = ("animal", "method", "result", "event_date", "is_effective")
    list_filter = ("method", "is_effective")
