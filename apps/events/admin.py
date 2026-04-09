from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin

from .models import CullingDecision, TransferRecord, WeighingRecord


@admin.register(WeighingRecord)
class WeighingRecordAdmin(SimpleHistoryAdmin):
    list_display = ("animal", "weight", "event_date", "is_effective", "tenant")
    list_filter = ("is_effective", "tenant")
    search_fields = ("animal__inventory_number", "animal__name")


@admin.register(TransferRecord)
class TransferRecordAdmin(SimpleHistoryAdmin):
    list_display = ("animal", "from_group", "to_group", "event_date", "is_effective")
    list_filter = ("is_effective", "tenant")


@admin.register(CullingDecision)
class CullingDecisionAdmin(SimpleHistoryAdmin):
    list_display = ("animal", "reason", "event_date", "is_effective")
    list_filter = ("reason", "is_effective", "tenant")
