from django.contrib import admin

from .models import (
    CountingCorrection,
    CountingEvent,
    CountingSession,
    HealthAssessment,
    HealthAssessmentEvidence,
    InferenceRun,
    ModelVersion,
)


@admin.register(ModelVersion)
class ModelVersionAdmin(admin.ModelAdmin):
    list_display = ("name", "task", "version", "status", "is_baseline", "device", "tenant", "created_at")
    list_filter = ("task", "status", "device", "is_baseline", "tenant")
    search_fields = ("name", "version")


@admin.register(InferenceRun)
class InferenceRunAdmin(admin.ModelAdmin):
    list_display = ("model_version", "status", "duration_ms", "initiated_by", "created_at")
    list_filter = ("status",)
    readonly_fields = ("created_at", "started_at", "finished_at", "duration_ms")


@admin.register(CountingSession)
class CountingSessionAdmin(admin.ModelAdmin):
    list_display = (
        "species", "direction", "status",
        "raw_count_in", "raw_count_out",
        "corrected_count_in", "corrected_count_out",
        "operator", "created_at",
    )
    list_filter = ("status", "direction", "species")


@admin.register(CountingEvent)
class CountingEventAdmin(admin.ModelAdmin):
    list_display = ("session", "direction", "confidence", "occurred_at", "is_corrected_out")
    list_filter = ("direction", "is_corrected_out")


@admin.register(CountingCorrection)
class CountingCorrectionAdmin(admin.ModelAdmin):
    list_display = ("session", "reason", "corrected_by", "created_at")
    list_filter = ("reason",)


class HealthAssessmentEvidenceInline(admin.TabularInline):
    model = HealthAssessmentEvidence
    extra = 0


@admin.register(HealthAssessment)
class HealthAssessmentAdmin(admin.ModelAdmin):
    list_display = (
        "animal", "species", "score", "confidence",
        "source", "manual_override", "is_effective", "assessed_at",
    )
    list_filter = ("source", "manual_override", "is_effective", "species")
    inlines = [HealthAssessmentEvidenceInline]


@admin.register(HealthAssessmentEvidence)
class HealthAssessmentEvidenceAdmin(admin.ModelAdmin):
    list_display = ("assessment", "feature_code", "feature_label", "weight")
