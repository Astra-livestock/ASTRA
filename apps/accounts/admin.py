from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.utils.translation import gettext_lazy

from .models import Tenant, User, UserActionLog


@admin.register(Tenant)
class TenantAdmin(admin.ModelAdmin):
    list_display = ["name", "is_active", "maintenance_mode", "created_at"]
    list_filter = ["is_active", "maintenance_mode"]
    search_fields = ["name"]
    readonly_fields = ["id", "created_at", "updated_at"]


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = ["email", "first_name", "last_name", "role", "tenant", "is_active"]
    list_filter = ["role", "is_active", "tenant"]
    search_fields = ["email", "first_name", "last_name"]
    ordering = ["email"]
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        (gettext_lazy("Персональные данные"), {"fields": ("first_name", "last_name")}),
        (gettext_lazy("Доступ"), {"fields": ("role", "tenant", "is_active", "is_staff", "is_superuser")}),
        (gettext_lazy("Даты"), {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (None, {
            "classes": ("wide",),
            "fields": ("email", "password1", "password2", "role", "tenant"),
        }),
    )
    readonly_fields = ["id", "last_login", "date_joined"]


@admin.register(UserActionLog)
class UserActionLogAdmin(admin.ModelAdmin):
    list_display = ["timestamp", "user", "action", "object_type", "is_support"]
    list_filter = ["action", "is_support", "timestamp"]
    search_fields = ["action", "object_type"]
    readonly_fields = [f.name for f in UserActionLog._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
