"""DRF-сериализаторы apps.cv_lab."""
from __future__ import annotations

from django.utils.translation import gettext
from rest_framework import serializers

from apps.cv.models import ModelVersion

from .models import (
    LabAnnotation,
    LabAuditLog,
    LabCountingGT,
    LabDataset,
    LabDatasetItem,
    LabSession,
)


# Поля-ссылки на ModelVersion принимают только общие модели и модели своего
# хозяйства: дообученная модель другого хозяйства → 400 «объект не существует».
# (Комментарий, а не docstring: docstring попал бы в описание схем OpenAPI.)
class VisibleModelVersionsMixin:

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        tenant = getattr(request, "tenant", None) or getattr(getattr(request, "user", None), "tenant", None)
        for field in self.fields.values():
            queryset = getattr(field, "queryset", None)
            if not field.read_only and queryset is not None and queryset.model is ModelVersion:
                field.queryset = ModelVersion.objects.visible_to(tenant)


class LabSessionSerializer(VisibleModelVersionsMixin, serializers.ModelSerializer):
    kind_display = serializers.CharField(source="get_kind_display", read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    created_by_email = serializers.EmailField(source="created_by.email", read_only=True)

    class Meta:
        model = LabSession
        fields = [
            "id",
            "tenant",
            "name",
            "description",
            "kind",
            "kind_display",
            "status",
            "status_display",
            "default_model_version",
            "created_by",
            "created_by_email",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "tenant", "created_by", "created_at", "updated_at"]


class LabAuditLogSerializer(serializers.ModelSerializer):
    user_email = serializers.EmailField(source="user.email", read_only=True)

    class Meta:
        model = LabAuditLog
        fields = ["id", "lab_session", "user", "user_email", "action", "payload_json", "created_at"]
        read_only_fields = fields


class LabDatasetSerializer(serializers.ModelSerializer):
    kind_display = serializers.CharField(source="get_kind_display", read_only=True)
    source_kind_display = serializers.CharField(source="get_source_kind_display", read_only=True)
    tenant_id = serializers.SerializerMethodField()

    class Meta:
        model = LabDataset
        fields = [
            "id",
            "lab_session",
            "tenant_id",
            "name",
            "description",
            "kind",
            "kind_display",
            "source_kind",
            "source_kind_display",
            "source_file",
            "classes_json",
            "num_classes",
            "num_items",
            "num_annotations",
            "created_by",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "tenant_id",
            "num_classes",
            "num_items",
            "num_annotations",
            "created_by",
            "created_at",
            "updated_at",
        ]

    def get_tenant_id(self, obj) -> str | None:
        return str(obj.lab_session.tenant_id)


class LabDatasetItemSerializer(serializers.ModelSerializer):
    image_url = serializers.SerializerMethodField()
    annotations_count = serializers.IntegerField(source="annotations.count", read_only=True)

    class Meta:
        model = LabDatasetItem
        fields = [
            "id",
            "dataset",
            "frame_index",
            "timestamp_sec",
            "source_video",
            "capture",
            "image",
            "image_url",
            "width",
            "height",
            "created_at",
            "annotations_count",
        ]
        read_only_fields = ["id", "image_url", "created_at", "annotations_count"]

    def get_image_url(self, obj) -> str | None:
        if obj.image:
            try:
                return obj.image.url
            except Exception:  # noqa: BLE001
                return None
        return None


class LabAnnotationSerializer(serializers.ModelSerializer):
    source_display = serializers.CharField(source="get_source_display", read_only=True)
    author_email = serializers.EmailField(source="author.email", read_only=True)

    class Meta:
        model = LabAnnotation
        fields = [
            "id",
            "item",
            "class_id",
            "class_name",
            "bbox_json",
            "source",
            "source_display",
            "author",
            "author_email",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "author", "created_at", "updated_at"]

    def validate_bbox_json(self, value):
        """bbox_json должен содержать `abs` (4 числа) и опционально `norm`."""
        if not isinstance(value, dict):
            raise serializers.ValidationError(gettext("bbox_json должен быть объектом."))
        abs_box = value.get("abs")
        if not abs_box or len(abs_box) != 4:
            raise serializers.ValidationError(
                gettext("bbox_json.abs должен быть массивом из 4 чисел [x1,y1,x2,y2].")
            )
        x1, y1, x2, y2 = (float(v) for v in abs_box)
        if x2 <= x1 or y2 <= y1:
            raise serializers.ValidationError(gettext("bbox: x2>x1 и y2>y1 обязательны."))
        return value


class LabCountingGTSerializer(serializers.ModelSerializer):
    class Meta:
        model = LabCountingGT
        fields = [
            "id",
            "dataset",
            "source_video",
            "counting_session",
            "gt_count_in",
            "gt_count_out",
            "gt_total",
            "notes",
            "created_at",
        ]
        read_only_fields = ["id", "created_at"]


class ExtractFramesSerializer(serializers.Serializer):
    """Параметры для POST /datasets/{id}/extract-from-video/."""

    uploaded_video_id = serializers.UUIDField()
    every_n_frames = serializers.IntegerField(default=30, min_value=1, max_value=1000)
    max_frames = serializers.IntegerField(default=200, min_value=1, max_value=10000)


class ImportDatasetSerializer(serializers.Serializer):
    """Параметры для POST /datasets/{id}/import/."""

    kind = serializers.ChoiceField(choices=["coco", "yolo", "voc", "csv"])
    file = serializers.FileField()


# ---------------------------------------------------------------------------
# Этап 3 — Прогоны и метрики
# ---------------------------------------------------------------------------
class LabRunSerializer(VisibleModelVersionsMixin, serializers.ModelSerializer):
    from .models import LabRun  # noqa: PLC0415

    status_display = serializers.CharField(source="get_status_display", read_only=True)
    kind_display = serializers.CharField(source="get_kind_display", read_only=True)
    model_version_label = serializers.SerializerMethodField()
    dataset_name = serializers.CharField(source="dataset.name", read_only=True)

    class Meta:
        from .models import LabRun  # noqa: PLC0415

        model = LabRun
        fields = [
            "id",
            "lab_session",
            "dataset",
            "dataset_name",
            "uploaded_video",
            "model_version",
            "model_version_label",
            "inference_run",
            "kind",
            "kind_display",
            "params_json",
            "status",
            "status_display",
            "progress_pct",
            "started_at",
            "finished_at",
            "error_message",
            "celery_task_id",
            "mlflow_run_id",
            "summary_json",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "inference_run",
            "status",
            "progress_pct",
            "started_at",
            "finished_at",
            "error_message",
            "celery_task_id",
            "mlflow_run_id",
            "summary_json",
            "created_at",
            "updated_at",
        ]

    def get_model_version_label(self, obj) -> str:
        return f"{obj.model_version.name} {obj.model_version.version}"


class LabPredictionSerializer(serializers.ModelSerializer):
    from .models import LabPrediction  # noqa: PLC0415

    class Meta:
        from .models import LabPrediction  # noqa: PLC0415

        model = LabPrediction
        fields = [
            "id",
            "run",
            "item",
            "frame_index",
            "bbox_json",
            "score",
            "class_id",
            "class_name",
            "latency_ms",
        ]
        read_only_fields = fields


class LabMetricSnapshotSerializer(serializers.ModelSerializer):
    from .models import LabMetricSnapshot  # noqa: PLC0415

    class Meta:
        from .models import LabMetricSnapshot  # noqa: PLC0415

        model = LabMetricSnapshot
        fields = ["id", "run", "kind", "data_json", "created_at"]
        read_only_fields = fields


# ---------------------------------------------------------------------------
# Этап 5 — Live-сессии
# ---------------------------------------------------------------------------
class LabLiveSessionSerializer(VisibleModelVersionsMixin, serializers.ModelSerializer):
    from .models import LabLiveSession  # noqa: PLC0415

    status_display = serializers.CharField(source="get_status_display", read_only=True)
    camera_label = serializers.SerializerMethodField()
    model_version_label = serializers.SerializerMethodField()

    class Meta:
        from .models import LabLiveSession  # noqa: PLC0415

        model = LabLiveSession
        fields = [
            "id",
            "lab_session",
            "camera",
            "camera_label",
            "model_version",
            "model_version_label",
            "status",
            "status_display",
            "duration_sec_target",
            "params_json",
            "summary_json",
            "started_at",
            "stopped_at",
            "error_message",
            "celery_task_id",
            "created_at",
        ]
        read_only_fields = [
            "id",
            "status",
            "summary_json",
            "started_at",
            "stopped_at",
            "error_message",
            "celery_task_id",
            "created_at",
        ]

    def get_camera_label(self, obj) -> str:
        return f"{obj.camera.kind} {obj.camera.serial_number or obj.camera_id}"

    def get_model_version_label(self, obj) -> str:
        return f"{obj.model_version.name} {obj.model_version.version}"


class LabTrainingJobSerializer(VisibleModelVersionsMixin, serializers.ModelSerializer):
    from .models import LabTrainingJob  # noqa: PLC0415

    status_display = serializers.CharField(source="get_status_display", read_only=True)
    base_model_label = serializers.SerializerMethodField()
    output_model_label = serializers.SerializerMethodField()

    class Meta:
        from .models import LabTrainingJob  # noqa: PLC0415

        model = LabTrainingJob
        fields = [
            "id",
            "lab_session",
            "base_model_version",
            "base_model_label",
            "output_model_version",
            "output_model_label",
            "dataset",
            "params_json",
            "status",
            "status_display",
            "progress_pct",
            "current_epoch",
            "best_metrics_json",
            "started_at",
            "finished_at",
            "error_message",
            "celery_task_id",
            "mlflow_run_id",
            "log_path",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "output_model_version",
            "status",
            "progress_pct",
            "current_epoch",
            "best_metrics_json",
            "started_at",
            "finished_at",
            "error_message",
            "celery_task_id",
            "mlflow_run_id",
            "log_path",
            "created_at",
            "updated_at",
        ]

    def get_base_model_label(self, obj) -> str | None:
        return f"{obj.base_model_version.name} {obj.base_model_version.version}" if obj.base_model_version_id else None

    def get_output_model_label(self, obj) -> str | None:
        return f"{obj.output_model_version.name} {obj.output_model_version.version}" if obj.output_model_version_id else None


class LabTrainingMetricSerializer(serializers.ModelSerializer):
    from .models import LabTrainingMetric  # noqa: PLC0415

    class Meta:
        from .models import LabTrainingMetric  # noqa: PLC0415

        model = LabTrainingMetric
        fields = ["id", "job", "epoch", "train_loss", "val_loss", "map_50", "map_50_95", "lr", "extra_json", "created_at"]
        read_only_fields = fields


class LabLiveTickSerializer(serializers.ModelSerializer):
    from .models import LabLiveTick  # noqa: PLC0415

    class Meta:
        from .models import LabLiveTick  # noqa: PLC0415

        model = LabLiveTick
        fields = [
            "id",
            "live_session",
            "ts",
            "fps_instant",
            "latency_ms",
            "num_detections",
            "avg_confidence",
            "cpu_pct",
            "gpu_pct",
            "mem_mb",
            "vram_mb",
        ]
        read_only_fields = fields
