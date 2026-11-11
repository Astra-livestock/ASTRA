from django.contrib import admin

from .models import (
    CameraDevice,
    CameraSession,
    Capture,
    MultiCameraSession,
    MultiCameraSessionDevice,
    PointCloud,
    RecordingSession,
)


@admin.register(CameraDevice)
class CameraDeviceAdmin(admin.ModelAdmin):
    list_display = ("name", "kind", "status", "tenant", "serial_number", "last_heartbeat_at", "is_active")
    list_filter = ("kind", "status", "is_active")
    search_fields = ("name", "serial_number", "agent_id")
    readonly_fields = ("created_at", "updated_at", "last_heartbeat_at")


@admin.register(CameraSession)
class CameraSessionAdmin(admin.ModelAdmin):
    list_display = ("name", "camera", "mode", "status", "operator", "created_at")
    list_filter = ("mode", "status", "is_archived")
    search_fields = ("name", "comment")
    readonly_fields = ("created_at", "started_at", "finished_at", "storage_prefix")


@admin.register(Capture)
class CaptureAdmin(admin.ModelAdmin):
    list_display = ("kind", "session", "camera", "captured_at", "is_mock")
    list_filter = ("kind", "is_mock")
    search_fields = ("file_path",)
    readonly_fields = ("created_at", "checksum_sha256", "size_bytes")


@admin.register(PointCloud)
class PointCloudAdmin(admin.ModelAdmin):
    list_display = ("kind", "file_format", "session", "captured_at", "num_points", "is_mock")
    list_filter = ("kind", "file_format", "is_mock")
    readonly_fields = ("created_at", "checksum_sha256", "size_bytes", "num_points")


@admin.register(RecordingSession)
class RecordingSessionAdmin(admin.ModelAdmin):
    list_display = ("id", "camera", "kind", "status", "fps_actual", "duration_sec", "frames_count", "is_mock", "created_at")
    list_filter = ("kind", "status", "is_mock")
    search_fields = ("id", "worker_id", "rgb_file_path")
    readonly_fields = (
        "created_at", "started_at", "finished_at", "fps_actual",
        "frames_count", "rgb_frames_count", "depth_frames_count",
        "duration_sec", "size_bytes", "checksum_sha256",
        "storage_prefix", "rgb_file_path", "depth_dir_path", "manifest_path",
        "backend", "partial_errors", "metadata_json",
    )


class MultiCameraSessionDeviceInline(admin.TabularInline):
    model = MultiCameraSessionDevice
    extra = 0
    fields = ("camera", "recording", "status", "start_offset_ms", "avg_frame_offset_ms", "error_message")
    readonly_fields = ("start_offset_ms", "avg_frame_offset_ms")


@admin.register(MultiCameraSession)
class MultiCameraSessionAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "mode", "status", "sync_mode", "operator", "started_at", "finished_at")
    list_filter = ("mode", "status", "sync_mode", "is_archived")
    search_fields = ("name", "comment")
    readonly_fields = (
        "created_at", "started_at", "finished_at",
        "storage_prefix", "manifest_path", "error_message",
    )
    inlines = [MultiCameraSessionDeviceInline]


@admin.register(MultiCameraSessionDevice)
class MultiCameraSessionDeviceAdmin(admin.ModelAdmin):
    list_display = ("multi_session", "camera", "recording", "status", "start_offset_ms")
    list_filter = ("status",)
    readonly_fields = ("start_offset_ms", "avg_frame_offset_ms")
