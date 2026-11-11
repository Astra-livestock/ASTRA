"""Django admin для apps.cv_lab — минимальная регистрация."""
from django.contrib import admin

from .models import (
    LabAnnotation,
    LabAuditLog,
    LabCountingGT,
    LabDataset,
    LabDatasetItem,
    LabMetricSnapshot,
    LabPrediction,
    LabRun,
    LabSession,
)


@admin.register(LabSession)
class LabSessionAdmin(admin.ModelAdmin):
    list_display = ("name", "tenant", "kind", "status", "created_by", "created_at")
    list_filter = ("kind", "status", "tenant")
    search_fields = ("name", "description")
    readonly_fields = ("id", "created_at", "updated_at")


@admin.register(LabAuditLog)
class LabAuditLogAdmin(admin.ModelAdmin):
    list_display = ("action", "lab_session", "user", "created_at")
    list_filter = ("action",)
    search_fields = ("action",)
    readonly_fields = ("id", "lab_session", "user", "action", "payload_json", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(LabDataset)
class LabDatasetAdmin(admin.ModelAdmin):
    list_display = ("name", "lab_session", "kind", "source_kind", "num_items", "num_annotations", "created_at")
    list_filter = ("kind", "source_kind")
    search_fields = ("name", "description")
    readonly_fields = ("id", "num_items", "num_annotations", "num_classes", "created_at", "updated_at")


@admin.register(LabDatasetItem)
class LabDatasetItemAdmin(admin.ModelAdmin):
    list_display = ("dataset", "frame_index", "source_video", "width", "height")
    list_filter = ("dataset",)
    readonly_fields = ("id", "created_at")


@admin.register(LabAnnotation)
class LabAnnotationAdmin(admin.ModelAdmin):
    list_display = ("item", "class_name", "class_id", "source", "author", "created_at")
    list_filter = ("source", "class_name")
    readonly_fields = ("id", "created_at", "updated_at")


@admin.register(LabCountingGT)
class LabCountingGTAdmin(admin.ModelAdmin):
    list_display = ("dataset", "source_video", "gt_count_in", "gt_count_out", "gt_total")
    list_filter = ("dataset",)
    readonly_fields = ("id", "created_at")


@admin.register(LabRun)
class LabRunAdmin(admin.ModelAdmin):
    list_display = ("model_version", "dataset", "status", "progress_pct", "created_at")
    list_filter = ("status", "kind")
    readonly_fields = ("id", "summary_json", "inference_run", "mlflow_run_id", "celery_task_id",
                       "started_at", "finished_at", "created_at", "updated_at")


@admin.register(LabPrediction)
class LabPredictionAdmin(admin.ModelAdmin):
    list_display = ("run", "frame_index", "class_name", "score", "latency_ms")
    list_filter = ("class_name",)


@admin.register(LabMetricSnapshot)
class LabMetricSnapshotAdmin(admin.ModelAdmin):
    list_display = ("run", "kind", "created_at")
    list_filter = ("kind",)
    readonly_fields = ("id", "run", "kind", "data_json", "created_at")
