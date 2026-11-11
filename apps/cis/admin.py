from django.contrib import admin

from apps.cis.models import CountryProfile, GovExportJob


@admin.register(CountryProfile)
class CountryProfileAdmin(admin.ModelAdmin):
    list_display = ("code", "name_ru", "currency_code", "gov_system", "is_active")
    search_fields = ("code", "name_ru", "currency_code")
    list_filter = ("gov_system", "is_active")


@admin.register(GovExportJob)
class GovExportJobAdmin(admin.ModelAdmin):
    list_display = (
        "id", "country_code", "gov_system", "job_type", "status",
        "record_count", "created_at",
    )
    list_filter = ("country_code", "gov_system", "status", "job_type")
    search_fields = ("id", "tenant__name")
    readonly_fields = (
        "id", "country_code", "gov_system", "job_type", "file_format",
        "record_count", "file_path", "tenant", "requested_by",
        "created_at", "updated_at", "submitted_at",
    )
