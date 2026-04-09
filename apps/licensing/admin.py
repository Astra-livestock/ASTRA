from django.contrib import admin

from .models import License, TokenBlacklist


@admin.register(License)
class LicenseAdmin(admin.ModelAdmin):
    list_display = ["tenant", "tier", "is_active", "expires_at", "last_checked_at"]
    list_filter = ["tier", "is_active"]
    search_fields = ["tenant__name", "key"]
    readonly_fields = ["id", "created_at", "updated_at"]


@admin.register(TokenBlacklist)
class TokenBlacklistAdmin(admin.ModelAdmin):
    list_display = ["jti", "token_type", "revoked_by", "revoked_at", "expires_at"]
    list_filter = ["token_type"]
    readonly_fields = ["id", "revoked_at"]
