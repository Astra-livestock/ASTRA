from django.contrib import admin

from .models import OutboxEvent, SyncConflictLog, SyncLog


@admin.register(OutboxEvent)
class OutboxEventAdmin(admin.ModelAdmin):
    list_display = ("event_type", "status", "attempts", "created_at", "sent_at", "tenant")
    list_filter = ("status", "event_type")
    search_fields = ("event_type", "idempotency_key")
    readonly_fields = ("id", "idempotency_key", "created_at", "sent_at")


@admin.register(SyncLog)
class SyncLogAdmin(admin.ModelAdmin):
    list_display = ("direction", "system", "event_type", "status", "created_at", "tenant")
    list_filter = ("direction", "system", "status")
    readonly_fields = ("id", "created_at")


@admin.register(SyncConflictLog)
class SyncConflictLogAdmin(admin.ModelAdmin):
    list_display = (
        "entity_type", "entity_id", "field", "requires_operator",
        "resolution", "resolved_at", "tenant",
    )
    list_filter = ("entity_type", "requires_operator", "resolution")
    readonly_fields = ("id", "created_at")
