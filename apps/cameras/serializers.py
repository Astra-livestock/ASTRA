"""
DRF-сериализаторы apps.cameras.
"""
from __future__ import annotations

from django.utils.translation import gettext_lazy
from rest_framework import serializers

from apps.core.mixins import TenantFilteredSerializerMixin

from .models import (
    CameraDevice,
    CameraSession,
    Capture,
    MultiCameraSession,
    MultiCameraSessionDevice,
    PointCloud,
    RecordingSession,
)


class CameraDeviceSerializer(TenantFilteredSerializerMixin, serializers.ModelSerializer):
    # location ограничена tenant'ом пользователя (species — глобальный справочник).
    tenant_filtered_fields = {"location": "core.Location"}

    class Meta:
        model = CameraDevice
        fields = [
            "id", "name", "kind", "serial_number", "agent_id",
            "location", "species", "status", "last_heartbeat_at", "last_error",
            "supports_rgb", "supports_depth", "supports_point_cloud", "supports_imu",
            "sdk_version", "default_resolution", "default_fps",
            "config_json", "is_active",
            "created_at", "updated_at",
        ]
        read_only_fields = [
            "id", "status", "last_heartbeat_at", "last_error",
            "sdk_version", "created_at", "updated_at",
        ]


class CameraDeviceStatusSerializer(serializers.Serializer):
    """Полезная нагрузка от camera-agent для heartbeat."""

    status = serializers.ChoiceField(
        choices=[c.value for c in CameraDevice.Status],
    )
    last_error = serializers.CharField(required=False, allow_blank=True, default="")
    sdk_version = serializers.CharField(required=False, allow_blank=True, default="")
    extra = serializers.JSONField(required=False, default=dict)


class CameraSessionSerializer(serializers.ModelSerializer):
    captures_count = serializers.IntegerField(source="captures.count", read_only=True)
    point_clouds_count = serializers.IntegerField(source="point_clouds.count", read_only=True)

    class Meta:
        model = CameraSession
        fields = [
            "id", "name", "mode", "status",
            "camera", "species", "animal", "location", "operator",
            "comment", "params_json",
            "started_at", "finished_at", "created_at",
            "storage_prefix", "is_archived",
            "captures_count", "point_clouds_count",
        ]
        read_only_fields = [
            "id", "status", "started_at", "finished_at", "created_at",
            "storage_prefix", "captures_count", "point_clouds_count",
        ]


class CaptureSerializer(serializers.ModelSerializer):
    file_url = serializers.SerializerMethodField()

    class Meta:
        model = Capture
        fields = [
            "id", "session", "camera", "animal",
            "kind", "file_path", "file_url",
            "mime_type", "file_format", "size_bytes", "checksum_sha256",
            "width", "height", "captured_at", "frame_index",
            "source_capture", "metadata_json", "is_mock", "created_at",
        ]
        read_only_fields = fields  # Capture иммутабельна для API.

    def get_file_url(self, obj) -> str | None:
        from .storage import file_url
        return file_url(obj.file_path)


class PointCloudSerializer(serializers.ModelSerializer):
    file_url = serializers.SerializerMethodField()

    class Meta:
        model = PointCloud
        fields = [
            "id", "session", "camera", "animal",
            "kind", "file_format", "file_path", "file_url",
            "size_bytes", "checksum_sha256", "num_points",
            "source_rgb", "source_depth", "parent_cloud",
            "captured_at", "metadata_json",
            "model_version", "is_mock", "created_at",
        ]
        read_only_fields = fields

    def get_file_url(self, obj) -> str | None:
        from .storage import file_url
        return file_url(obj.file_path)


# --- Action serializers (для POST-эндпоинтов viewset'ов) ---
class StartSessionSerializer(serializers.Serializer):
    camera_id = serializers.UUIDField()
    mode = serializers.ChoiceField(
        choices=[c.value for c in CameraSession.Mode],
        default=CameraSession.Mode.MANUAL,
    )
    species_id = serializers.UUIDField(required=False, allow_null=True)
    animal_id = serializers.UUIDField(required=False, allow_null=True)
    location_id = serializers.UUIDField(required=False, allow_null=True)
    name = serializers.CharField(required=False, allow_blank=True, default="")
    comment = serializers.CharField(required=False, allow_blank=True, default="")
    params = serializers.JSONField(required=False, default=dict)


class FinishSessionSerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=[
            CameraSession.Status.COMPLETED.value,
            CameraSession.Status.CANCELLED.value,
            CameraSession.Status.FAILED.value,
        ],
        default=CameraSession.Status.COMPLETED.value,
    )


class ReconstructPointCloudSerializer(serializers.Serializer):
    voxel_size_m = serializers.FloatField(default=0.01, min_value=0.001, max_value=1.0)
    statistical_nb = serializers.IntegerField(default=20, min_value=3, max_value=200)
    statistical_std_ratio = serializers.FloatField(default=2.0, min_value=0.1, max_value=10.0)


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------
class RecordingSessionSerializer(serializers.ModelSerializer):
    class Meta:
        model = RecordingSession
        fields = [
            "id", "camera", "camera_session", "multi_session",
            "kind", "status", "backend",
            "fps_target", "fps_actual", "width", "height",
            "duration_max_sec", "frames_max",
            "frames_count", "rgb_frames_count", "depth_frames_count",
            "duration_sec", "size_bytes", "checksum_sha256",
            "storage_prefix", "rgb_file_path", "depth_dir_path", "manifest_path",
            "started_at", "finished_at", "created_at",
            "error_message", "partial_errors", "metadata_json", "is_mock",
        ]
        read_only_fields = fields


def _strip_nul_bytes(value):
    # Postgres JSONB отвергает NUL-byte (U+0000) с DataError; рекурсивно
    # убираем их из строк/ключей перед сохранением в metadata_json.
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {_strip_nul_bytes(k): _strip_nul_bytes(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_strip_nul_bytes(v) for v in value]
    return value


class StartRecordingSerializer(serializers.Serializer):
    # camera_id опционален: вьюха берёт камеру из CameraSession; если поле
    # передано — оно проверяется на совпадение с session.camera (см. views.py).
    camera_id = serializers.UUIDField(required=False, allow_null=True)
    kind = serializers.ChoiceField(
        choices=[c.value for c in RecordingSession.Kind],
        default=RecordingSession.Kind.RGB_VIDEO,
    )
    fps = serializers.IntegerField(default=15, min_value=1, max_value=120)
    duration_max_sec = serializers.IntegerField(required=False, allow_null=True, min_value=1, max_value=86_400)
    frames_max = serializers.IntegerField(required=False, allow_null=True, min_value=1, max_value=10_000_000)
    camera_session_id = serializers.UUIDField(required=False, allow_null=True)
    params = serializers.JSONField(required=False, default=dict)

    def validate_params(self, value):
        return _strip_nul_bytes(value)


# ---------------------------------------------------------------------------
# Multi-camera
# ---------------------------------------------------------------------------
class MultiCameraSessionDeviceSerializer(serializers.ModelSerializer):
    class Meta:
        model = MultiCameraSessionDevice
        fields = [
            "id", "multi_session", "camera", "recording",
            "status", "start_offset_ms", "avg_frame_offset_ms", "error_message",
        ]
        read_only_fields = fields


class MultiCameraSessionSerializer(serializers.ModelSerializer):
    devices = MultiCameraSessionDeviceSerializer(many=True, read_only=True)
    devices_count = serializers.IntegerField(source="devices.count", read_only=True)

    class Meta:
        model = MultiCameraSession
        fields = [
            "id", "name", "mode", "status", "sync_mode",
            "species", "location", "operator",
            "comment", "params_json",
            "started_at", "finished_at", "created_at",
            "storage_prefix", "manifest_path", "error_message",
            "is_archived",
            "devices_count", "devices",
        ]
        read_only_fields = [
            "id", "status", "started_at", "finished_at", "created_at",
            "storage_prefix", "manifest_path", "error_message",
            "devices", "devices_count",
        ]


class StartMultiCameraSessionSerializer(serializers.Serializer):
    cameras = serializers.ListField(
        child=serializers.UUIDField(),
        min_length=1,
        max_length=16,
        help_text=gettext_lazy("UUID-ы CameraDevice; от 1 до 16 камер."),
    )
    mode = serializers.ChoiceField(
        choices=[c.value for c in MultiCameraSession.Mode],
        default=MultiCameraSession.Mode.MANUAL,
    )
    sync_mode = serializers.ChoiceField(
        choices=[c.value for c in MultiCameraSession.SyncMode],
        default=MultiCameraSession.SyncMode.SOFTWARE,
    )
    kind = serializers.ChoiceField(
        choices=[c.value for c in RecordingSession.Kind],
        default=RecordingSession.Kind.RGB_VIDEO,
    )
    fps = serializers.IntegerField(default=15, min_value=1, max_value=120)
    duration_max_sec = serializers.IntegerField(required=False, allow_null=True, min_value=1, max_value=86_400)
    frames_max = serializers.IntegerField(required=False, allow_null=True, min_value=1, max_value=10_000_000)
    species_id = serializers.UUIDField(required=False, allow_null=True)
    location_id = serializers.UUIDField(required=False, allow_null=True)
    name = serializers.CharField(required=False, allow_blank=True, default="")
    comment = serializers.CharField(required=False, allow_blank=True, default="")
    params = serializers.JSONField(required=False, default=dict)
