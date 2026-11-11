from django.contrib import admin

from apps.feed.models import (
    FeedBatch,
    FeedItem,
    FeedStockBalance,
    FeedStockMovement,
    FeedSupplier,
    FeedWarehouse,
)


@admin.register(FeedItem)
class FeedItemAdmin(admin.ModelAdmin):
    list_display = ("name", "sku", "feed_type", "unit", "tenant", "is_active")
    list_filter = ("feed_type", "is_active", "tenant")
    search_fields = ("name", "sku")


@admin.register(FeedSupplier)
class FeedSupplierAdmin(admin.ModelAdmin):
    list_display = ("name", "inn", "tenant", "is_active")
    list_filter = ("is_active", "tenant")
    search_fields = ("name", "inn")


@admin.register(FeedWarehouse)
class FeedWarehouseAdmin(admin.ModelAdmin):
    list_display = ("name", "location", "tenant", "is_active")
    list_filter = ("is_active", "tenant")
    search_fields = ("name",)


@admin.register(FeedBatch)
class FeedBatchAdmin(admin.ModelAdmin):
    list_display = ("feed_item", "batch_number", "supplier",
                    "manufactured_at", "expires_at", "initial_quantity",
                    "unit_cost", "is_quarantined", "tenant")
    list_filter = ("is_quarantined", "tenant", "feed_item__feed_type")
    search_fields = ("batch_number", "feed_item__name")
    date_hierarchy = "manufactured_at"


@admin.register(FeedStockMovement)
class FeedStockMovementAdmin(admin.ModelAdmin):
    list_display = ("movement_date", "movement_type", "batch", "warehouse",
                    "quantity", "tenant", "recorded_by")
    list_filter = ("movement_type", "tenant")
    search_fields = ("batch__feed_item__name", "document_no")
    date_hierarchy = "movement_date"
    readonly_fields = ("idempotency_key", "correlation_uuid", "created_at")


@admin.register(FeedStockBalance)
class FeedStockBalanceAdmin(admin.ModelAdmin):
    list_display = ("batch", "warehouse", "quantity", "last_movement_at", "tenant")
    list_filter = ("tenant", "warehouse")
    search_fields = ("batch__feed_item__name",)
    readonly_fields = ("last_movement_at",)
