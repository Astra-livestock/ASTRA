from django.contrib import admin

from apps.rations.models import FeedingRecord, Ration, RationAssignment, RationLine


class RationLineInline(admin.TabularInline):
    model = RationLine
    extra = 1
    fields = ("feed_item", "quantity_per_head_per_day", "unit", "note")


@admin.register(Ration)
class RationAdmin(admin.ModelAdmin):
    list_display = ("name", "target_species", "target_status", "is_active", "tenant")
    list_filter = ("target_status", "is_active", "tenant")
    search_fields = ("name",)
    inlines = [RationLineInline]


@admin.register(RationAssignment)
class RationAssignmentAdmin(admin.ModelAdmin):
    list_display = ("ration", "housing_group", "start_date", "end_date",
                    "is_active", "tenant")
    list_filter = ("is_active", "tenant")
    search_fields = ("ration__name", "housing_group__name")
    date_hierarchy = "start_date"


@admin.register(FeedingRecord)
class FeedingRecordAdmin(admin.ModelAdmin):
    list_display = ("fed_at", "housing_group", "ration_assignment",
                    "head_count", "expected_cost", "actual_cost", "currency")
    list_filter = ("currency", "tenant")
    date_hierarchy = "fed_at"
    readonly_fields = ("created_at",)
