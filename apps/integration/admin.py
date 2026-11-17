from django.contrib import admin, messages
from django.utils.translation import gettext, gettext_lazy

from .models import OutboxEvent, ReconciliationConflict, SyncConflictLog, SyncLog


@admin.register(OutboxEvent)
class OutboxEventAdmin(admin.ModelAdmin):
    list_display = ("event_type", "status", "attempts", "created_at", "sent_at", "notified_at", "tenant")
    list_filter = ("status", "event_type")
    search_fields = ("event_type", "idempotency_key", "application_id")
    readonly_fields = ("id", "idempotency_key", "created_at", "sent_at", "notified_at")
    actions = ["retry_selected"]

    @admin.action(description=gettext_lazy("Повторить обработку выбранных событий"))
    def retry_selected(self, request, queryset):
        from .services import OutboxRetryError, retry_outbox_event

        done, skipped = 0, []
        for event in queryset:
            try:
                retry_outbox_event(event)
                done += 1
            except OutboxRetryError as exc:
                skipped.append(f"{event.event_type}: {exc}")
        if done:
            self.message_user(request, gettext('Повторено: {done}.').format(done=done), messages.SUCCESS)
        for line in skipped[:10]:
            self.message_user(request, line, messages.WARNING)


@admin.register(ReconciliationConflict)
class ReconciliationConflictAdmin(admin.ModelAdmin):
    list_display = ("entity_type", "entity_guid", "status", "detected_at", "resolved_at", "tenant")
    list_filter = ("status", "entity_type")
    search_fields = ("entity_guid",)
    readonly_fields = ("id", "detected_at")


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
