"""Модели apps.cv_lab.

Этап 1: каркас — LabSession (центральная сущность) и LabAuditLog (иммутабельный аудит).
Следующие этапы добавят LabDataset, LabRun, LabLiveSession, LabTrainingJob.
"""
from __future__ import annotations

import math
import uuid

from django.conf import settings
from django.db import models


class LabSession(models.Model):
    """Сессия лаборатории — объединяет связанные с конкретным расследованием
    датасеты, прогоны моделей, live-сессии и задачи дообучения.

    Привязывается к tenant; видна только admin/temp_admin того же tenant'а.
    """

    class Kind(models.TextChoices):
        OFFLINE_VIDEO = "offline_video", "Офлайн-анализ видео"
        LIVE_CAMERA = "live_camera", "Live-камера"
        TRAINING = "training", "Дообучение модели"

    class Status(models.TextChoices):
        DRAFT = "draft", "Черновик"
        ACTIVE = "active", "Активна"
        ARCHIVED = "archived", "Архив"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="lab_sessions",
        verbose_name="Хозяйство",
    )
    name = models.CharField("Название", max_length=200)
    description = models.TextField("Описание", blank=True)
    kind = models.CharField(
        "Тип сессии", max_length=20, choices=Kind.choices, default=Kind.OFFLINE_VIDEO
    )
    status = models.CharField(
        "Статус", max_length=20, choices=Status.choices, default=Status.DRAFT
    )
    default_model_version = models.ForeignKey(
        "cv.ModelVersion",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_sessions",
        verbose_name="Модель по умолчанию",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_sessions_created",
        verbose_name="Создатель",
    )
    created_at = models.DateTimeField("Создана", auto_now_add=True)
    updated_at = models.DateTimeField("Обновлена", auto_now=True)

    class Meta:
        verbose_name = "Сессия лаборатории CV"
        verbose_name_plural = "Сессии лаборатории CV"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "-created_at"], name="lab_session_tenant_idx"),
            models.Index(
                fields=["tenant", "kind", "status"], name="lab_session_kind_status_idx"
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.get_kind_display()})"


class LabAuditLog(models.Model):
    """Иммутабельный аудит-лог действий в лаборатории.

    Фиксирует: создание/удаление датасетов, запуски прогонов, экспорт, промоут
    моделей. Используется как для траблшутинга, так и для compliance:
    раздел работает с моделями в production-реестре.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    lab_session = models.ForeignKey(
        LabSession,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_logs",
        verbose_name="Сессия",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_audit_logs",
        verbose_name="Пользователь",
    )
    action = models.CharField("Действие", max_length=100)
    payload_json = models.JSONField("Полезная нагрузка", default=dict, blank=True)
    created_at = models.DateTimeField("Время", auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "Запись аудита лаборатории"
        verbose_name_plural = "Аудит лаборатории CV"
        ordering = ["-created_at"]

    def __str__(self):
        who = self.user.email if self.user else "—"
        return f"{who} — {self.action} — {self.created_at:%Y-%m-%d %H:%M}"

    def save(self, *args, **kwargs):
        if self.pk and LabAuditLog.objects.filter(pk=self.pk).exists():
            raise ValueError("LabAuditLog is immutable — updates are not allowed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("LabAuditLog is immutable — deletion is not allowed.")


# ---------------------------------------------------------------------------
# Этап 2 — Датасеты и аннотации
# ---------------------------------------------------------------------------
def _dataset_upload_path(instance, filename):
    """Путь для загружаемых zip/json архивов (COCO/YOLO/VOC). Tenant + dataset id."""
    tenant_id = instance.lab_session.tenant_id if instance.lab_session_id else "global"
    return f"cv_lab/datasets/{tenant_id}/{instance.id}/source/{filename}"


class LabDataset(models.Model):
    """Датасет лаборатории — сборка кадров (LabDatasetItem) + разметки (LabAnnotation).

    Источники:
      - import: загруженный COCO/YOLO/Pascal-VOC архив,
      - csv_counts: только счётчики in/out per video (для counting-метрик),
      - from_uploaded_video: кадры извлечены из существующего UploadedVideo,
      - manual_annotator: пустой датасет, разметка вручную в UI.
    """

    class Kind(models.TextChoices):
        BBOX_DETECTION = "bbox_detection", "Детекция (bbox)"
        COUNTING_GT = "counting_gt", "GT счётчиков"
        MIXED = "mixed", "Смешанный"

    class SourceKind(models.TextChoices):
        COCO_JSON = "coco_json", "COCO JSON"
        YOLO_ZIP = "yolo_zip", "YOLO zip"
        PASCAL_VOC = "pascal_voc", "Pascal VOC"
        CSV_COUNTS = "csv_counts", "CSV counts"
        FROM_UPLOADED_VIDEO = "from_uploaded_video", "Извлечён из видео"
        MANUAL_ANNOTATOR = "manual_annotator", "Ручная разметка"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    lab_session = models.ForeignKey(
        LabSession,
        on_delete=models.CASCADE,
        related_name="datasets",
        verbose_name="Сессия",
    )
    name = models.CharField("Название", max_length=200)
    kind = models.CharField(
        "Тип", max_length=20, choices=Kind.choices, default=Kind.BBOX_DETECTION
    )
    source_kind = models.CharField(
        "Источник", max_length=30, choices=SourceKind.choices, default=SourceKind.MANUAL_ANNOTATOR
    )
    source_file = models.FileField(
        "Файл источника",
        upload_to=_dataset_upload_path,
        max_length=512,
        null=True,
        blank=True,
    )
    classes_json = models.JSONField(
        "Классы",
        default=list,
        blank=True,
        help_text='Список вида [{"id": 0, "name": "sheep"}, ...]',
    )
    num_classes = models.PositiveIntegerField("Число классов", default=0)
    num_items = models.PositiveIntegerField("Число кадров", default=0)
    num_annotations = models.PositiveIntegerField("Число bbox-разметок", default=0)
    description = models.TextField("Описание", blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_datasets_created",
    )
    created_at = models.DateTimeField("Создан", auto_now_add=True)
    updated_at = models.DateTimeField("Обновлён", auto_now=True)

    class Meta:
        verbose_name = "Датасет лаборатории"
        verbose_name_plural = "Датасеты лаборатории"
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["lab_session", "-created_at"], name="lab_dataset_session_idx"
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.get_kind_display()})"

    @property
    def tenant_id(self):
        return self.lab_session.tenant_id

    def recount(self):
        """Пересчитать num_items / num_annotations / num_classes."""
        self.num_items = self.items.count()
        self.num_annotations = LabAnnotation.objects.filter(item__dataset=self).count()
        self.num_classes = len(self.classes_json or [])
        self.save(update_fields=["num_items", "num_annotations", "num_classes", "updated_at"])


def _dataset_item_image_path(instance, filename):
    return (
        f"cv_lab/datasets/{instance.dataset.lab_session.tenant_id}/"
        f"{instance.dataset_id}/frames/{filename}"
    )


class LabDatasetItem(models.Model):
    """Один кадр датасета.

    Может быть либо ссылкой на существующий cv.Capture / cv.UploadedVideo + frame_index,
    либо самостоятельным JPG в media/cv_lab/datasets/<id>/frames/.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    dataset = models.ForeignKey(
        LabDataset, on_delete=models.CASCADE, related_name="items", verbose_name="Датасет"
    )
    frame_index = models.IntegerField("Индекс кадра", default=0)
    timestamp_sec = models.FloatField("Timestamp (с)", null=True, blank=True)
    source_video = models.ForeignKey(
        "cv.UploadedVideo",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_dataset_items",
        verbose_name="Источник: загруженное видео",
    )
    capture = models.ForeignKey(
        "cameras.Capture",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_dataset_items",
        verbose_name="Источник: capture",
    )
    image = models.ImageField(
        "Кадр",
        upload_to=_dataset_item_image_path,
        max_length=512,
        null=True,
        blank=True,
    )
    width = models.PositiveIntegerField("Ширина", default=0)
    height = models.PositiveIntegerField("Высота", default=0)
    created_at = models.DateTimeField("Создан", auto_now_add=True)

    class Meta:
        verbose_name = "Кадр датасета"
        verbose_name_plural = "Кадры датасета"
        ordering = ["dataset", "frame_index"]
        constraints = [
            models.UniqueConstraint(
                fields=["dataset", "frame_index", "source_video"],
                name="lab_dataset_item_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["dataset", "frame_index"], name="lab_item_dataset_idx"),
        ]

    def __str__(self):
        return f"frame#{self.frame_index} of {self.dataset.name}"


class LabAnnotation(models.Model):
    """Один bounding box на конкретном кадре датасета.

    bbox_json хранит координаты в двух системах одновременно: нормированные
    (0..1, удобно для портабельности между разрешениями) и абсолютные пиксели
    (удобно для рендера). Источник разметки — для аудита и фильтрации.
    """

    class Source(models.TextChoices):
        MANUAL = "manual", "Ручная разметка"
        IMPORT = "import", "Импорт"
        FROM_CORRECTION = "from_correction", "Из корректировки оператора"
        MODEL_PSEUDO = "model_pseudo", "Псевдо-разметка моделью"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    item = models.ForeignKey(
        LabDatasetItem,
        on_delete=models.CASCADE,
        related_name="annotations",
        verbose_name="Кадр",
    )
    class_id = models.PositiveSmallIntegerField("ID класса", default=0)
    class_name = models.CharField("Название класса", max_length=100, default="sheep")
    bbox_json = models.JSONField(
        "bbox (норм. 0..1 + абс.)",
        default=dict,
        help_text='{"norm": [x1,y1,x2,y2], "abs": [x1,y1,x2,y2]}',
    )
    source = models.CharField(
        "Источник", max_length=30, choices=Source.choices, default=Source.MANUAL
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_annotations",
        verbose_name="Автор",
    )
    created_at = models.DateTimeField("Создан", auto_now_add=True)
    updated_at = models.DateTimeField("Обновлён", auto_now=True)

    class Meta:
        verbose_name = "Аннотация (bbox)"
        verbose_name_plural = "Аннотации (bbox)"
        ordering = ["item", "id"]
        indexes = [
            models.Index(fields=["item"], name="lab_annot_item_idx"),
            models.Index(fields=["class_id"], name="lab_annot_class_idx"),
        ]

    def __str__(self):
        return f"{self.class_name} on {self.item}"


class LabCountingGT(models.Model):
    """Ground truth для метрик подсчёта: ожидаемые in/out per загруженное видео.

    Источники: CSV-импорт (LabDataset с source_kind=csv_counts) или
    зафиксированная корректировка оператора (proxy GT).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    dataset = models.ForeignKey(
        LabDataset,
        on_delete=models.CASCADE,
        related_name="counting_gts",
        verbose_name="Датасет",
    )
    source_video = models.ForeignKey(
        "cv.UploadedVideo",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_counting_gts",
        verbose_name="Видео",
    )
    counting_session = models.ForeignKey(
        "cv.CountingSession",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_counting_gts",
        verbose_name="Сессия подсчёта",
    )
    gt_count_in = models.IntegerField("GT in", default=0)
    gt_count_out = models.IntegerField("GT out", default=0)
    gt_total = models.IntegerField("GT всего", default=0)
    notes = models.TextField("Заметки", blank=True)
    created_at = models.DateTimeField("Создан", auto_now_add=True)

    class Meta:
        verbose_name = "GT подсчёта"
        verbose_name_plural = "GT подсчёта"
        ordering = ["dataset", "-created_at"]

    def __str__(self):
        return f"GT in={self.gt_count_in} out={self.gt_count_out} ({self.dataset.name})"


# ---------------------------------------------------------------------------
# Этап 3 — Прогоны моделей, предсказания, метрики
# ---------------------------------------------------------------------------
class LabRun(models.Model):
    """Один прогон модели на датасете/видео. Производит LabPrediction + LabMetricSnapshot."""

    class Kind(models.TextChoices):
        OFFLINE_DATASET = "offline_dataset", "Офлайн на датасете"
        OFFLINE_VIDEO = "offline_video", "Офлайн на видео"

    class Status(models.TextChoices):
        PENDING = "pending", "Ожидает запуска"
        RUNNING = "running", "Выполняется"
        COMPLETED = "completed", "Завершён"
        FAILED = "failed", "Ошибка"
        CANCELLED = "cancelled", "Отменён"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    lab_session = models.ForeignKey(
        LabSession,
        on_delete=models.CASCADE,
        related_name="runs",
        verbose_name="Сессия",
    )
    dataset = models.ForeignKey(
        LabDataset,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="runs",
        verbose_name="Датасет",
    )
    uploaded_video = models.ForeignKey(
        "cv.UploadedVideo",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_runs",
        verbose_name="Видео",
    )
    model_version = models.ForeignKey(
        "cv.ModelVersion",
        on_delete=models.PROTECT,
        related_name="lab_runs",
        verbose_name="Модель",
    )
    inference_run = models.ForeignKey(
        "cv.InferenceRun",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_runs",
        verbose_name="Запись инференса",
    )
    kind = models.CharField(
        "Тип", max_length=30, choices=Kind.choices, default=Kind.OFFLINE_DATASET
    )
    params_json = models.JSONField(
        "Параметры",
        default=dict,
        blank=True,
        help_text='{"conf_threshold": 0.25, "iou_threshold": 0.45, "frame_skip": 1, "iou_for_eval": 0.5}',
    )
    status = models.CharField(
        "Статус", max_length=20, choices=Status.choices, default=Status.PENDING
    )
    progress_pct = models.PositiveSmallIntegerField("Прогресс, %", default=0)
    started_at = models.DateTimeField("Старт", null=True, blank=True)
    finished_at = models.DateTimeField("Финиш", null=True, blank=True)
    error_message = models.TextField("Сообщение об ошибке", blank=True)
    celery_task_id = models.CharField("Celery task id", max_length=100, blank=True)
    mlflow_run_id = models.CharField("MLflow run id", max_length=100, blank=True)
    summary_json = models.JSONField(
        "Сводка",
        default=dict,
        blank=True,
        help_text="Готовая сводка для дашборда: mAP, P, R, FPS p50, CPU%, RAM MB, и т.д.",
    )
    created_at = models.DateTimeField("Создан", auto_now_add=True)
    updated_at = models.DateTimeField("Обновлён", auto_now=True)

    class Meta:
        verbose_name = "Прогон лаборатории"
        verbose_name_plural = "Прогоны лаборатории"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["lab_session", "-created_at"], name="lab_run_session_idx"),
            models.Index(fields=["status"], name="lab_run_status_idx"),
        ]

    def __str__(self):
        return f"{self.model_version} on {self.dataset or self.uploaded_video} ({self.get_status_display()})"

    @property
    def tenant_id(self):
        return self.lab_session.tenant_id


class LabPrediction(models.Model):
    """Одна детекция от модели на конкретном кадре в рамках LabRun.

    Хранится отдельно (а не как JSON в LabRun.summary_json), чтобы можно
    было считать PR-кривую, ROC, confusion matrix через pandas-агрегаты.
    """

    id = models.BigAutoField(primary_key=True)
    run = models.ForeignKey(
        LabRun,
        on_delete=models.CASCADE,
        related_name="predictions",
        verbose_name="Прогон",
    )
    item = models.ForeignKey(
        LabDatasetItem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="predictions",
        verbose_name="Кадр",
    )
    frame_index = models.IntegerField("Индекс кадра", default=0)
    bbox_json = models.JSONField("bbox", default=dict)
    score = models.FloatField("Confidence", default=0.0)
    class_id = models.PositiveSmallIntegerField("Класс", default=0)
    class_name = models.CharField("Имя класса", max_length=100, default="object")
    latency_ms = models.FloatField("Latency, мс", default=0.0)
    created_at = models.DateTimeField("Создан", auto_now_add=True)

    class Meta:
        verbose_name = "Предсказание модели"
        verbose_name_plural = "Предсказания модели"
        ordering = ["run", "frame_index", "-score"]
        indexes = [
            models.Index(fields=["run", "frame_index"], name="lab_pred_run_idx"),
            models.Index(fields=["run", "class_id"], name="lab_pred_class_idx"),
        ]

    def __str__(self):
        return f"{self.run_id}: кадр {self.frame_index}, score {self.score:.2f}"


class LabMetricSnapshot(models.Model):
    """Финальный снимок метрик одного типа (detection|counting|technical|behavioral).

    Один LabRun → несколько снимков (по одному на каждую категорию). Данные
    хранятся в JSON в формате, готовом для plotly.js без доп. обработки.
    """

    class Kind(models.TextChoices):
        DETECTION = "detection", "Метрики детекции"
        COUNTING = "counting", "Метрики подсчёта"
        TECHNICAL = "technical", "Технические метрики"
        BEHAVIORAL = "behavioral", "Поведенческие метрики"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(
        LabRun,
        on_delete=models.CASCADE,
        related_name="metrics",
        verbose_name="Прогон",
    )
    kind = models.CharField("Тип", max_length=20, choices=Kind.choices)
    data_json = models.JSONField("Данные", default=dict)
    created_at = models.DateTimeField("Создан", auto_now_add=True)

    class Meta:
        verbose_name = "Метрики прогона"
        verbose_name_plural = "Метрики прогона"
        ordering = ["run", "kind"]
        constraints = [
            models.UniqueConstraint(fields=["run", "kind"], name="lab_metric_uniq"),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} for {self.run}"

    def save(self, *args, **kwargs):
        # Метрики при вырожденных данных (один класс, нет разметки) дают NaN/inf,
        # а JSON в PostgreSQL их не принимает — прогон падал целиком.
        self.data_json = finite_json(self.data_json)
        super().save(*args, **kwargs)


def finite_json(value):
    """Заменить NaN и ±inf на None во вложенных dict/list (JSON-совместимость)."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: finite_json(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [finite_json(v) for v in value]
    return value


# ---------------------------------------------------------------------------
# Этап 5 — Live-сессии с камер
# ---------------------------------------------------------------------------
class LabLiveSession(models.Model):
    """Live-сессия: подключение к камере + инференс + SSE-телеметрия."""

    class Status(models.TextChoices):
        PENDING = "pending", "Ожидает запуска"
        RUNNING = "running", "Идёт"
        STOPPED = "stopped", "Остановлена"
        FAILED = "failed", "Ошибка"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    lab_session = models.ForeignKey(
        LabSession,
        on_delete=models.CASCADE,
        related_name="live_sessions",
        verbose_name="Сессия",
    )
    camera = models.ForeignKey(
        "cameras.CameraDevice",
        on_delete=models.PROTECT,
        related_name="lab_live_sessions",
        verbose_name="Камера",
    )
    model_version = models.ForeignKey(
        "cv.ModelVersion",
        on_delete=models.PROTECT,
        related_name="lab_live_sessions",
        verbose_name="Модель",
    )
    status = models.CharField(
        "Статус", max_length=20, choices=Status.choices, default=Status.PENDING
    )
    duration_sec_target = models.PositiveIntegerField("Длительность, сек", default=60)
    params_json = models.JSONField("Параметры", default=dict, blank=True)
    summary_json = models.JSONField("Сводка по итогам", default=dict, blank=True)
    started_at = models.DateTimeField("Старт", null=True, blank=True)
    stopped_at = models.DateTimeField("Стоп", null=True, blank=True)
    error_message = models.TextField("Ошибка", blank=True)
    celery_task_id = models.CharField("Celery task id", max_length=100, blank=True)
    created_at = models.DateTimeField("Создана", auto_now_add=True)

    class Meta:
        verbose_name = "Live-сессия лаборатории"
        verbose_name_plural = "Live-сессии лаборатории"
        ordering = ["-created_at"]

    def __str__(self):
        return f"Live: {self.camera} + {self.model_version}"

    @property
    def tenant_id(self):
        return self.lab_session.tenant_id


class LabLiveTick(models.Model):
    """Один tick телеметрии live-сессии (записывается ~раз в 500мс).

    Не индексируется по timestamp — для запросов берём last N через ordering.
    Cleanup-policy: данные старше N часов чистит beat-task.
    """

    id = models.BigAutoField(primary_key=True)
    live_session = models.ForeignKey(
        LabLiveSession,
        on_delete=models.CASCADE,
        related_name="ticks",
    )
    ts = models.DateTimeField("Время", auto_now_add=True, db_index=True)
    fps_instant = models.FloatField("FPS", default=0.0)
    latency_ms = models.FloatField("Latency, мс", default=0.0)
    num_detections = models.PositiveIntegerField("Кол-во детекций", default=0)
    avg_confidence = models.FloatField("Avg confidence", default=0.0)
    cpu_pct = models.FloatField("CPU, %", default=0.0)
    gpu_pct = models.FloatField("GPU, %", null=True, blank=True)
    mem_mb = models.FloatField("RAM, МБ", default=0.0)
    vram_mb = models.FloatField("VRAM, МБ", null=True, blank=True)

    class Meta:
        verbose_name = "Live tick"
        verbose_name_plural = "Live ticks"
        ordering = ["live_session", "ts"]
        indexes = [
            models.Index(fields=["live_session", "-ts"], name="lab_tick_session_idx"),
        ]


# ---------------------------------------------------------------------------
# Этап 7 — Дообучение модели
# ---------------------------------------------------------------------------

    def __str__(self):
        return f"{self.live_session_id} @ {self.ts:%H:%M:%S}: {self.num_detections} детекций"


class LabTrainingJob(models.Model):
    """Задача дообучения YOLO-модели на размеченном LabDataset."""

    class Status(models.TextChoices):
        PENDING = "pending", "В очереди"
        RUNNING = "running", "Идёт обучение"
        COMPLETED = "completed", "Завершено"
        FAILED = "failed", "Ошибка"
        CANCELLED = "cancelled", "Отменено"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    lab_session = models.ForeignKey(
        LabSession,
        on_delete=models.CASCADE,
        related_name="training_jobs",
        verbose_name="Сессия",
    )
    base_model_version = models.ForeignKey(
        "cv.ModelVersion",
        on_delete=models.PROTECT,
        related_name="lab_training_jobs_as_base",
        verbose_name="Базовая модель",
    )
    output_model_version = models.ForeignKey(
        "cv.ModelVersion",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_training_jobs_as_output",
        verbose_name="Новая модель (результат)",
    )
    dataset = models.ForeignKey(
        LabDataset,
        on_delete=models.PROTECT,
        related_name="training_jobs",
        verbose_name="Датасет",
    )
    params_json = models.JSONField(
        "Параметры",
        default=dict,
        blank=True,
        help_text='{"epochs": 20, "batch_size": 16, "imgsz": 640, "lr": 0.01, "augment": true}',
    )
    status = models.CharField(
        "Статус", max_length=20, choices=Status.choices, default=Status.PENDING
    )
    progress_pct = models.PositiveSmallIntegerField("Прогресс, %", default=0)
    current_epoch = models.PositiveIntegerField("Текущая эпоха", default=0)
    best_metrics_json = models.JSONField("Лучшие метрики", default=dict, blank=True)
    started_at = models.DateTimeField("Старт", null=True, blank=True)
    finished_at = models.DateTimeField("Финиш", null=True, blank=True)
    error_message = models.TextField("Ошибка", blank=True)
    celery_task_id = models.CharField("Celery task id", max_length=100, blank=True)
    mlflow_run_id = models.CharField("MLflow run id", max_length=100, blank=True)
    log_path = models.CharField("Путь к логам", max_length=512, blank=True)
    created_at = models.DateTimeField("Создан", auto_now_add=True)
    updated_at = models.DateTimeField("Обновлён", auto_now=True)

    class Meta:
        verbose_name = "Задача дообучения"
        verbose_name_plural = "Задачи дообучения"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["lab_session", "-created_at"], name="lab_train_session_idx"),
            models.Index(fields=["status"], name="lab_train_status_idx"),
        ]

    def __str__(self):
        return f"Training {self.base_model_version} → {self.status}"

    @property
    def tenant_id(self):
        return self.lab_session.tenant_id


class LabTrainingMetric(models.Model):
    """Метрики за одну эпоху обучения (train_loss, val_loss, mAP@0.5, lr)."""

    id = models.BigAutoField(primary_key=True)
    job = models.ForeignKey(
        LabTrainingJob,
        on_delete=models.CASCADE,
        related_name="epoch_metrics",
        verbose_name="Задача",
    )
    epoch = models.PositiveIntegerField("Эпоха", default=0)
    train_loss = models.FloatField("Train loss", null=True, blank=True)
    val_loss = models.FloatField("Val loss", null=True, blank=True)
    map_50 = models.FloatField("mAP@0.5", null=True, blank=True)
    map_50_95 = models.FloatField("mAP@[.5:.95]", null=True, blank=True)
    lr = models.FloatField("Learning rate", null=True, blank=True)
    extra_json = models.JSONField("Доп. данные", default=dict, blank=True)
    created_at = models.DateTimeField("Время", auto_now_add=True)

    class Meta:
        verbose_name = "Метрика эпохи обучения"
        verbose_name_plural = "Метрики обучения"
        ordering = ["job", "epoch"]
        constraints = [
            models.UniqueConstraint(fields=["job", "epoch"], name="lab_train_metric_uniq"),
        ]

    def __str__(self):
        return f"{self.job_id}: эпоха {self.epoch}"

