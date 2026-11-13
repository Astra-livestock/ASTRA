"""
Phase 3 (P2) — Django admin для IoT-моделей.

Раньше IoTDevice/TelemetryRecord не были видны в /admin/ — это блокировало
support-инженеру быструю диагностику без ручного SQL. Теперь:
    - IoTDevice: list, фильтры по tenant/type/status, поиск по external_id/name
    - TelemetryRecord: read-only (модель append-only); можно только смотреть.
"""
from __future__ import annotations

from django.contrib import admin
from django.utils.translation import gettext_lazy

from .models import IoTDevice, TelemetryRecord


@admin.register(IoTDevice)
class IoTDeviceAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "external_id",
        "device_type",
        "status",
        "tenant",
        "last_seen_at",
        "created_at",
    )
    list_filter = ("status", "device_type", "tenant")
    search_fields = ("external_id", "name", "firmware_version")
    readonly_fields = ("id", "created_at", "updated_at", "last_seen_at")
    ordering = ("-created_at",)
    autocomplete_fields = ("tenant", "location", "housing_group")

    fieldsets = (
        (None, {
            "fields": ("id", "tenant", "external_id", "name", "device_type", "status"),
        }),
        (gettext_lazy("Размещение"), {
            "fields": ("location", "housing_group"),
        }),
        (gettext_lazy("Прошивка / связь"), {
            "fields": ("firmware_version", "last_seen_at"),
        }),
        (gettext_lazy("Доп. данные"), {
            "fields": ("metadata",),
            "classes": ("collapse",),
        }),
        ("Audit", {
            "fields": ("created_at", "updated_at"),
            "classes": ("collapse",),
        }),
    )


@admin.register(TelemetryRecord)
class TelemetryRecordAdmin(admin.ModelAdmin):
    """
    TelemetryRecord — append-only audit-log. Admin показывает данные только
    для чтения; UI-удаление/редактирование заблокировано на нескольких уровнях
    (модель + DB-trigger), но дополнительно отключаем здесь.
    """
    list_display = (
        "measured_at",
        "device",
        "metric",
        "value_numeric",
        "unit",
        "tenant",
    )
    list_filter = ("metric", "tenant", "device")
    search_fields = ("source_message_id", "device__external_id", "value_text")
    readonly_fields = (
        "id", "device", "tenant", "metric", "value_numeric", "value_text",
        "unit", "raw_payload", "source_message_id", "measured_at", "received_at",
    )
    ordering = ("-measured_at",)
    date_hierarchy = "measured_at"

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        # Просмотр detail-страницы разрешён, но все поля readonly_fields.
        return True
