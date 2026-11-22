from __future__ import annotations

from django.utils import timezone
from django.utils.translation import gettext
from rest_framework import serializers

from .models import (
    CountingCorrection,
    CountingEvent,
    CountingSession,
    DifficultFrame,
    HeadcountReconciliation,
    HealthAssessment,
    HealthAssessmentEvidence,
    InferenceRun,
    ModelVersion,
    UploadedVideo,
)


def _validate_recorded_at(attrs):
    """Время съёмки не может быть в будущем: с него берётся поголовье по учёту."""
    recorded_at = attrs.get("recorded_at")
    if recorded_at is not None and recorded_at > timezone.now():
        raise serializers.ValidationError({"recorded_at": gettext("Время съёмки не может быть в будущем.")})


class ModelVersionSerializer(serializers.ModelSerializer):
    class Meta:
        model = ModelVersion
        fields = [
            "id", "tenant", "name", "task", "version", "framework", "weights_path",
            "device", "config_json", "metrics_json", "dataset_version",
            "status", "is_baseline", "notes", "created_at", "updated_at",
        ]
        read_only_fields = ["id", "tenant", "created_at", "updated_at"]


class InferenceRunSerializer(serializers.ModelSerializer):
    class Meta:
        model = InferenceRun
        fields = [
            "id", "model_version", "session", "source_capture", "source_point_cloud",
            "status", "started_at", "finished_at", "duration_ms", "device",
            "input_params", "result_json", "error_message",
            "initiated_by", "created_at",
        ]
        read_only_fields = fields


class CountingEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = CountingEvent
        fields = [
            "id", "session", "direction", "track_id", "confidence",
            "bbox_json", "frame_capture", "frame_index", "video_time_sec", "occurred_at",
            "is_corrected_out", "created_at",
        ]
        read_only_fields = fields


class CountingCorrectionSerializer(serializers.ModelSerializer):
    class Meta:
        model = CountingCorrection
        fields = [
            "id", "session", "target_event",
            "before_count_in", "before_count_out",
            "after_count_in", "after_count_out",
            "reason", "note", "corrected_by", "created_at",
        ]
        read_only_fields = ["id", "before_count_in", "before_count_out", "corrected_by", "created_at"]


class CountingSessionSerializer(serializers.ModelSerializer):
    effective_count_in = serializers.IntegerField(read_only=True)
    effective_count_out = serializers.IntegerField(read_only=True)
    net_count = serializers.IntegerField(read_only=True)
    is_confirmed = serializers.BooleanField(read_only=True)
    confirmed_count_in = serializers.IntegerField(read_only=True, allow_null=True)
    confirmed_count_out = serializers.IntegerField(read_only=True, allow_null=True)
    confirmed_net = serializers.IntegerField(read_only=True, allow_null=True)
    expected_difference = serializers.IntegerField(read_only=True, allow_null=True)
    weak_candidate_share = serializers.FloatField(read_only=True, allow_null=True)
    possible_undercount = serializers.BooleanField(read_only=True)
    no_candidates = serializers.BooleanField(read_only=True)

    # Пока сессия черновик, можно поправить её настройку; результат и статус
    # меняются только действиями run / confirm / correct / reject.
    EDITABLE_AFTER_START = {"notes"}

    class Meta:
        model = CountingSession
        fields = [
            "id", "camera", "camera_session", "species", "location", "target_group",
            "purpose", "expected_count", "expected_difference", "recorded_at",
            "weak_candidate_share", "possible_undercount", "no_candidates",
            "direction", "status", "zone_config",
            "raw_count_in", "raw_count_out",
            "corrected_count_in", "corrected_count_out",
            "effective_count_in", "effective_count_out", "net_count",
            "is_confirmed", "confirmed_count_in", "confirmed_count_out", "confirmed_net",
            "confidence",
            "started_at", "finished_at", "operator", "reviewer",
            "review_requested_at", "reviewed_at", "review_outcome", "review_note",
            "detector_kind", "pipeline_params",
            "model_version", "notes",
            "created_at", "updated_at",
        ]
        read_only_fields = [
            "id", "status", "raw_count_in", "raw_count_out",
            "corrected_count_in", "corrected_count_out", "confidence",
            "started_at", "finished_at", "operator", "reviewer",
            "review_requested_at", "reviewed_at", "review_outcome", "review_note",
            "detector_kind", "pipeline_params",
            "created_at", "updated_at",
        ]

    def validate(self, attrs):
        request = self.context.get("request")
        tenant_id = getattr(getattr(request, "user", None), "tenant_id", None)
        for field_name in ("camera", "camera_session", "location", "target_group"):
            obj = attrs.get(field_name)
            if obj is not None and obj.tenant_id != tenant_id:
                raise serializers.ValidationError({
                    field_name: gettext("{field_name} принадлежит другому хозяйству.").format(field_name=field_name),
                })
        _validate_recorded_at(attrs)
        purpose = attrs.get("purpose", getattr(self.instance, "purpose", CountingSession.Purpose.FULL_RECOUNT))
        if attrs.get("expected_count") is not None and purpose != CountingSession.Purpose.MOVEMENT:
            raise serializers.ValidationError({
                "expected_count": gettext("Ожидаемое число задаётся только для перемещения части животных."),
            })
        return attrs

    def update(self, instance, validated_data):
        if instance.status != CountingSession.Status.DRAFT:
            locked = set(validated_data) - self.EDITABLE_AFTER_START
            if locked:
                raise serializers.ValidationError({
                    name: gettext("После запуска подсчёта это поле изменить нельзя.") for name in sorted(locked)
                })
        return super().update(instance, validated_data)


class HeadcountReconciliationSerializer(serializers.ModelSerializer):
    target_group_name = serializers.CharField(source="target_group.name", read_only=True)

    class Meta:
        model = HeadcountReconciliation
        fields = [
            "id", "session", "target_group", "target_group_name",
            "expected_count", "observed_count", "discrepancy",
            "registry_snapshot", "snapshot_at", "changed_since_recording",
            "status", "resolution", "resolution_note", "resolved_by", "resolved_at",
            "transfer_events", "culling_events",
            "created_at", "updated_at",
        ]
        read_only_fields = fields


class ResolveReconciliationSerializer(serializers.Serializer):
    resolution = serializers.ChoiceField(choices=HeadcountReconciliation.Resolution.values)
    note = serializers.CharField(required=False, allow_blank=True, default="")
    transfer_ids = serializers.ListField(child=serializers.UUIDField(), required=False, default=list)
    culling_ids = serializers.ListField(child=serializers.UUIDField(), required=False, default=list)


class ConfirmCountingSerializer(serializers.Serializer):
    note = serializers.CharField(required=False, allow_blank=True, default="")


class RejectCountingSerializer(serializers.Serializer):
    note = serializers.CharField()


class HealthAssessmentEvidenceSerializer(serializers.ModelSerializer):
    class Meta:
        model = HealthAssessmentEvidence
        fields = ["id", "feature_code", "feature_label", "value_text", "value_numeric", "weight"]


class HealthAssessmentSerializer(serializers.ModelSerializer):
    evidence_items = HealthAssessmentEvidenceSerializer(many=True, read_only=True)

    class Meta:
        model = HealthAssessment
        fields = [
            "id", "species", "animal", "unknown_animal_ref",
            "source_capture", "source_point_cloud", "session", "inference_run",
            "score", "confidence", "explanation", "evidence_json",
            "source", "model_version",
            "manual_override", "parent_assessment",
            "reviewer", "reviewer_comment", "assessed_at", "created_at",
            "is_effective", "evidence_items",
        ]
        read_only_fields = fields


# --- Action serializers ---
class RunCountingSerializer(serializers.Serializer):
    model_version_id = serializers.UUIDField(required=False, allow_null=True)


class ApplyCountingCorrectionSerializer(serializers.Serializer):
    after_count_in = serializers.IntegerField(min_value=0)
    after_count_out = serializers.IntegerField(min_value=0)
    reason = serializers.ChoiceField(choices=[c.value for c in CountingCorrection.Reason])
    note = serializers.CharField(required=False, allow_blank=True, default="")
    target_event_id = serializers.UUIDField(required=False, allow_null=True)


class ScoreHealthSerializer(serializers.Serializer):
    capture_id = serializers.UUIDField()
    species_id = serializers.UUIDField()
    animal_id = serializers.UUIDField(required=False, allow_null=True)
    unknown_animal_ref = serializers.CharField(required=False, allow_blank=True, default="")
    model_version_id = serializers.UUIDField(required=False, allow_null=True)


class OverrideHealthSerializer(serializers.Serializer):
    score = serializers.IntegerField(min_value=1, max_value=5)
    explanation = serializers.CharField()
    reviewer_comment = serializers.CharField(required=False, allow_blank=True, default="")


# ---------------------------------------------------------------------------
# UploadedVideo
# ---------------------------------------------------------------------------
class UploadedVideoSerializer(serializers.ModelSerializer):
    file_url = serializers.SerializerMethodField()
    overlay_video_url = serializers.SerializerMethodField()
    report_csv_url = serializers.SerializerMethodField()
    counting_session_id = serializers.UUIDField(source="counting_session.id", read_only=True)

    class Meta:
        model = UploadedVideo
        fields = [
            "id", "tenant", "uploaded_by",
            "file", "file_url", "original_name", "size_bytes", "sha256", "mime_type",
            "duration_sec", "fps", "width", "height",
            "species", "model_version",
            "mode", "frame_skip", "zone_config", "direction",
            "target_group", "purpose", "expected_count", "recorded_at",
            "status", "progress_pct",
            "started_at", "finished_at", "error_message",
            "result_json", "report_csv_url", "overlay_video_url",
            "counting_session_id", "celery_task_id",
            "created_at", "updated_at",
        ]
        read_only_fields = [
            "id", "tenant", "uploaded_by", "file_url",
            "size_bytes", "sha256", "mime_type",
            "duration_sec", "fps", "width", "height",
            "target_group", "purpose", "expected_count", "recorded_at",
            "status", "progress_pct",
            "started_at", "finished_at", "error_message",
            "result_json", "report_csv_url", "overlay_video_url",
            "counting_session_id", "celery_task_id",
            "created_at", "updated_at",
        ]

    def _media_url(self, relative_path):
        if not relative_path:
            return ""
        from django.conf import settings as dj_settings
        media_url = (dj_settings.MEDIA_URL or "/media/").rstrip("/")
        return f"{media_url}/{relative_path.lstrip('/')}"

    def get_file_url(self, obj) -> str | None:
        try:
            return obj.file.url
        except Exception:
            return ""

    def get_overlay_video_url(self, obj) -> str | None:
        return self._media_url(obj.overlay_video_path)

    def get_report_csv_url(self, obj) -> str | None:
        return self._media_url(obj.report_csv_path)


class UploadedVideoCreateSerializer(serializers.Serializer):
    """Серверная валидация при создании. Нагрузочные проверки делаются в view."""
    file = serializers.FileField()
    species_id = serializers.UUIDField(required=False, allow_null=True)
    model_version_id = serializers.UUIDField(required=False, allow_null=True)
    mode = serializers.ChoiceField(
        choices=[c[0] for c in UploadedVideo.Mode.choices],
        required=False,
        default=UploadedVideo.Mode.FAST,
    )
    frame_skip = serializers.IntegerField(min_value=1, max_value=60, required=False, default=3)
    direction = serializers.ChoiceField(
        choices=[c[0] for c in CountingSession.Direction.choices],
        required=False,
        default=CountingSession.Direction.INTO_PEN,
    )
    zone_config = serializers.JSONField(required=False, default=dict)
    target_group_id = serializers.UUIDField(required=False, allow_null=True)
    purpose = serializers.ChoiceField(
        choices=[c[0] for c in CountingSession.Purpose.choices],
        required=False,
        default=CountingSession.Purpose.FULL_RECOUNT,
    )
    expected_count = serializers.IntegerField(min_value=0, required=False, allow_null=True)
    recorded_at = serializers.DateTimeField(required=False, allow_null=True)

    def validate(self, attrs):
        _validate_recorded_at(attrs)
        if attrs.get("expected_count") is not None and attrs.get("purpose") != CountingSession.Purpose.MOVEMENT:
            raise serializers.ValidationError({
                "expected_count": gettext("Ожидаемое число задаётся только для перемещения части животных."),
            })
        return attrs


class StartUploadedVideoSerializer(serializers.Serializer):
    render_overlay = serializers.BooleanField(required=False, default=False)


# ---------------------------------------------------------------------------
# DifficultFrame
# ---------------------------------------------------------------------------
class DifficultFrameSerializer(serializers.ModelSerializer):
    preview_url = serializers.SerializerMethodField()

    class Meta:
        model = DifficultFrame
        fields = [
            "id", "tenant",
            "uploaded_video", "counting_session", "source_capture", "model_version",
            "frame_index", "timestamp_sec", "reason", "confidence",
            "detections_json", "notes",
            "preview_image", "preview_url",
            "is_reviewed", "reviewed_by", "reviewed_at",
            "created_at",
        ]
        read_only_fields = fields

    def get_preview_url(self, obj) -> str | None:
        try:
            return obj.preview_image.url if obj.preview_image else ""
        except Exception:
            return ""


class MarkReviewedSerializer(serializers.Serializer):
    notes = serializers.CharField(required=False, allow_blank=True, default="")
