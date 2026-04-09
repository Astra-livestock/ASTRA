from django.contrib import admin

from .models import Notification, NotificationRule


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ("title", "user", "notification_type", "is_read", "email_sent", "created_at")
    list_filter = ("notification_type", "is_read", "email_sent")
    search_fields = ("title", "message", "user__email")
    readonly_fields = ("id", "created_at")


@admin.register(NotificationRule)
class NotificationRuleAdmin(admin.ModelAdmin):
    list_display = ("event_type", "channel", "is_active", "target_roles", "tenant")
    list_filter = ("channel", "is_active")
