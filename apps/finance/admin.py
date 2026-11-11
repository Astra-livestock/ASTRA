from django.contrib import admin

from apps.finance.models import (
    BatchAnimal,
    CostAllocation,
    CostCategory,
    CostCenter,
    CostEntry,
    ProductionBatch,
    RevenueEntry,
)


@admin.register(CostCenter)
class CostCenterAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "center_type", "parent", "is_active", "tenant")
    list_filter = ("center_type", "is_active", "tenant")
    search_fields = ("code", "name")


@admin.register(CostCategory)
class CostCategoryAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "category_type", "is_indirect",
                    "default_allocation_method", "is_active", "tenant")
    list_filter = ("category_type", "is_indirect", "is_active", "tenant")
    search_fields = ("code", "name")


@admin.register(ProductionBatch)
class ProductionBatchAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "batch_type", "status",
                    "start_date", "end_date", "head_count", "tenant")
    list_filter = ("batch_type", "status", "tenant")
    search_fields = ("code", "name")


@admin.register(BatchAnimal)
class BatchAnimalAdmin(admin.ModelAdmin):
    list_display = ("batch", "animal", "joined_at", "left_at", "tenant")
    list_filter = ("tenant",)


@admin.register(CostEntry)
class CostEntryAdmin(admin.ModelAdmin):
    list_display = ("event_date", "category", "amount", "currency",
                    "target_animal", "target_group", "is_effective", "tenant")
    list_filter = ("category", "source", "is_effective", "currency", "tenant")
    search_fields = ("description", "document_no")
    date_hierarchy = "event_date"
    readonly_fields = (
        "idempotency_key", "source", "source_type", "source_id",
        "created_at", "is_effective",
    )


@admin.register(RevenueEntry)
class RevenueEntryAdmin(admin.ModelAdmin):
    list_display = ("event_date", "source", "amount", "currency",
                    "target_animal", "target_group", "tenant")
    list_filter = ("source", "currency", "tenant")
    search_fields = ("description", "document_no")
    date_hierarchy = "event_date"
    readonly_fields = ("idempotency_key", "created_at")


@admin.register(CostAllocation)
class CostAllocationAdmin(admin.ModelAdmin):
    list_display = ("cost_entry", "target_animal", "target_group", "target_batch",
                    "allocated_amount", "method", "tenant")
    list_filter = ("method", "tenant")
