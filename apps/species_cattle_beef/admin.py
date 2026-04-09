from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin

from .models import CarcassEvaluation, FeedingRecord


@admin.register(FeedingRecord)
class FeedingRecordAdmin(SimpleHistoryAdmin):
    list_display = ("animal", "feed_type", "amount_kg", "cost", "event_date", "is_effective")
    list_filter = ("is_effective",)


@admin.register(CarcassEvaluation)
class CarcassEvaluationAdmin(admin.ModelAdmin):
    list_display = ("animal", "carcass_weight", "dressing_pct", "evaluation_date")
