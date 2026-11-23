"""Модели apps.cv_lab.

LabSession — центральная сущность лаборатории, LabAuditLog — неизменяемый журнал
действий; к сессии относятся датасеты и аннотации (LabDataset), прогоны моделей
и метрики (LabRun), live-сессии с камер (LabLiveSession) и дообучение (LabTrainingJob).
"""
from __future__ import annotations

import math
import uuid

from django.conf import settings
from django.db import models
from django.utils.translation import gettext, gettext_lazy


class LabSession(models.Model):
    """Сессия лаборатории — объединяет связанные с конкретным расследованием
    датасеты, прогоны моделей, live-сессии и задачи дообучения.

    Привязывается к tenant; видна только admin/temp_admin того же tenant'а.
    """

    class Kind(models.TextChoices):
        OFFLINE_VIDEO = "offline_video", gettext_lazy("Офлайн-анализ видео")
        LIVE_CAMERA = "live_camera", gettext_lazy("Камера в реальном времени")
        TRAINING = "training", gettext_lazy("Дообучение модели")

    class Status(models.TextChoices):
        DRAFT = "draft", gettext_lazy("Черновик")
        ACTIVE = "active", gettext_lazy("Активна")
        ARCHIVED = "archived", gettext_lazy("Архив")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="lab_sessions",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    name = models.CharField(gettext_lazy("Название"), max_length=200)
    description = models.TextField(gettext_lazy("Описание"), blank=True)
    kind = models.CharField(
        gettext_lazy("Тип сессии"), max_length=20, choices=Kind.choices, default=Kind.OFFLINE_VIDEO
    )
    status = models.CharField(
        gettext_lazy("Статус"), max_length=20, choices=Status.choices, default=Status.DRAFT
    )
    default_model_version = models.ForeignKey(
        "cv.ModelVersion",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_sessions",
        verbose_name=gettext_lazy("Модель по умолчанию"),
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_sessions_created",
        verbose_name=gettext_lazy("Создатель"),
    )
    created_at = models.DateTimeField(gettext_lazy("Создана"), auto_now_add=True)
    updated_at = models.DateTimeField(gettext_lazy("Обновлена"), auto_now=True)

    class Meta:
        verbose_name = gettext_lazy("Сессия лаборатории CV")
        verbose_name_plural = gettext_lazy("Сессии лаборатории CV")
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
        verbose_name=gettext_lazy("Сессия"),
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_audit_logs",
        verbose_name=gettext_lazy("Пользователь"),
    )
    action = models.CharField(gettext_lazy("Действие"), max_length=100)
    payload_json = models.JSONField(gettext_lazy("Полезная нагрузка"), default=dict, blank=True)
    created_at = models.DateTimeField(gettext_lazy("Время"), auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = gettext_lazy("Запись аудита лаборатории")
        verbose_name_plural = gettext_lazy("Аудит лаборатории CV")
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
# Датасеты и аннотации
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
        BBOX_DETECTION = "bbox_detection", gettext_lazy("Обнаружение (рамка)")
        COUNTING_GT = "counting_gt", gettext_lazy("GT счётчиков")
        MIXED = "mixed", gettext_lazy("Смешанный")

    class SourceKind(models.TextChoices):
        COCO_JSON = "coco_json", "COCO JSON"
        YOLO_ZIP = "yolo_zip", "YOLO zip"
        PASCAL_VOC = "pascal_voc", "Pascal VOC"
        CSV_COUNTS = "csv_counts", "CSV counts"
        FROM_UPLOADED_VIDEO = "from_uploaded_video", gettext_lazy("Извлечён из видео")
        MANUAL_ANNOTATOR = "manual_annotator", gettext_lazy("Ручная разметка")
        MOT_VIDEO = "mot_video", gettext_lazy("Видео с разметкой треков MOT")
        COCO_VIDEO = "coco_video", gettext_lazy("Видео с покадровой разметкой COCO")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    lab_session = models.ForeignKey(
        LabSession,
        on_delete=models.CASCADE,
        related_name="datasets",
        verbose_name=gettext_lazy("Сессия"),
    )
    name = models.CharField(gettext_lazy("Название"), max_length=200)
    kind = models.CharField(
        gettext_lazy("Тип"), max_length=20, choices=Kind.choices, default=Kind.BBOX_DETECTION
    )
    source_kind = models.CharField(
        gettext_lazy("Источник"), max_length=30, choices=SourceKind.choices, default=SourceKind.MANUAL_ANNOTATOR
    )
    source_file = models.FileField(
        gettext_lazy("Файл источника"),
        upload_to=_dataset_upload_path,
        max_length=512,
        null=True,
        blank=True,
    )
    classes_json = models.JSONField(
        gettext_lazy("Классы"),
        default=list,
        blank=True,
        help_text=gettext_lazy('Список вида [{"id": 0, "name": "sheep"}, ...]'),
    )
    num_classes = models.PositiveIntegerField(gettext_lazy("Число классов"), default=0)
    num_items = models.PositiveIntegerField(gettext_lazy("Число кадров"), default=0)
    num_annotations = models.PositiveIntegerField(gettext_lazy("Число рамок разметки"), default=0)
    description = models.TextField(gettext_lazy("Описание"), blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_datasets_created",
    )
    created_at = models.DateTimeField(gettext_lazy("Создан"), auto_now_add=True)
    updated_at = models.DateTimeField(gettext_lazy("Обновлён"), auto_now=True)

    class Meta:
        verbose_name = gettext_lazy("Датасет лаборатории")
        verbose_name_plural = gettext_lazy("Датасеты лаборатории")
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
        LabDataset, on_delete=models.CASCADE, related_name="items", verbose_name=gettext_lazy("Датасет")
    )
    frame_index = models.IntegerField(gettext_lazy("Индекс кадра"), default=0)
    timestamp_sec = models.FloatField(gettext_lazy("Метка времени, с"), null=True, blank=True)
    source_video = models.ForeignKey(
        "cv.UploadedVideo",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_dataset_items",
        verbose_name=gettext_lazy("Источник: загруженное видео"),
    )
    capture = models.ForeignKey(
        "cameras.Capture",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_dataset_items",
        verbose_name=gettext_lazy("Источник: снимок камеры"),
    )
    image = models.ImageField(
        gettext_lazy("Кадр"),
        upload_to=_dataset_item_image_path,
        max_length=512,
        null=True,
        blank=True,
    )
    width = models.PositiveIntegerField(gettext_lazy("Ширина"), default=0)
    height = models.PositiveIntegerField(gettext_lazy("Высота"), default=0)
    # Условия съёмки для разбивки метрик (например near / dense / distant).
    tags = models.JSONField(gettext_lazy("Теги кадра"), default=list, blank=True)
    # Явный эталонный подсчёт кадра; пусто — эталон равен числу рамок разметки.
    gt_count = models.PositiveIntegerField(gettext_lazy("Эталонное число животных"), null=True, blank=True)
    created_at = models.DateTimeField(gettext_lazy("Создан"), auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Кадр датасета")
        verbose_name_plural = gettext_lazy("Кадры датасета")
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
        MANUAL = "manual", gettext_lazy("Ручная разметка")
        IMPORT = "import", gettext_lazy("Импорт")
        FROM_CORRECTION = "from_correction", gettext_lazy("Из корректировки оператора")
        MODEL_PSEUDO = "model_pseudo", gettext_lazy("Псевдо-разметка моделью")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    item = models.ForeignKey(
        LabDatasetItem,
        on_delete=models.CASCADE,
        related_name="annotations",
        verbose_name=gettext_lazy("Кадр"),
    )
    class_id = models.PositiveSmallIntegerField(gettext_lazy("ID класса"), default=0)
    class_name = models.CharField(gettext_lazy("Название класса"), max_length=100, default="sheep")
    bbox_json = models.JSONField(
        gettext_lazy("Рамка (нормированная 0…1 и в пикселях)"),
        default=dict,
        help_text='{"norm": [x1,y1,x2,y2], "abs": [x1,y1,x2,y2]}',
    )
    source = models.CharField(
        gettext_lazy("Источник"), max_length=30, choices=Source.choices, default=Source.MANUAL
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_annotations",
        verbose_name=gettext_lazy("Автор"),
    )
    created_at = models.DateTimeField(gettext_lazy("Создан"), auto_now_add=True)
    updated_at = models.DateTimeField(gettext_lazy("Обновлён"), auto_now=True)

    class Meta:
        verbose_name = gettext_lazy("Разметка (рамка)")
        verbose_name_plural = gettext_lazy("Разметка (рамки)")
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

    class Source(models.TextChoices):
        REFERENCE = "reference", gettext_lazy("Независимый эталон (разметка, ручной подсчёт)")
        SYNTHETIC = "synthetic", gettext_lazy("Синтетическое видео")
        OPERATOR = "operator", gettext_lazy("Исправление оператора (косвенный эталон)")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    dataset = models.ForeignKey(
        LabDataset,
        on_delete=models.CASCADE,
        related_name="counting_gts",
        verbose_name=gettext_lazy("Датасет"),
    )
    source_video = models.ForeignKey(
        "cv.UploadedVideo",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_counting_gts",
        verbose_name=gettext_lazy("Видео"),
    )
    counting_session = models.ForeignKey(
        "cv.CountingSession",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_counting_gts",
        verbose_name=gettext_lazy("Сессия подсчёта"),
    )
    gt_count_in = models.IntegerField("GT in", default=0)
    gt_count_out = models.IntegerField("GT out", default=0)
    gt_total = models.IntegerField(gettext_lazy("GT всего"), default=0)
    # Исправление оператора — не независимый эталон: сравнение с ним проверяет
    # модель против человека, который видел её же результат. В отчёты точности
    # такие записи по умолчанию не входят.
    source = models.CharField(
        gettext_lazy("Источник эталона"), max_length=20, choices=Source.choices, default=Source.REFERENCE,
    )
    notes = models.TextField(gettext_lazy("Заметки"), blank=True)
    created_at = models.DateTimeField(gettext_lazy("Создан"), auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("GT подсчёта")
        verbose_name_plural = gettext_lazy("GT подсчёта")
        ordering = ["dataset", "-created_at"]

    def __str__(self):
        return f"GT in={self.gt_count_in} out={self.gt_count_out} ({self.dataset.name})"


# ---------------------------------------------------------------------------
# Прогоны моделей, предсказания, метрики
# ---------------------------------------------------------------------------
class LabRun(models.Model):
    """Один прогон модели на датасете/видео. Производит LabPrediction + LabMetricSnapshot."""

    class Kind(models.TextChoices):
        OFFLINE_DATASET = "offline_dataset", gettext_lazy("Офлайн на датасете")
        OFFLINE_VIDEO = "offline_video", gettext_lazy("Офлайн на видео")

    class Status(models.TextChoices):
        PENDING = "pending", gettext_lazy("Ожидает запуска")
        RUNNING = "running", gettext_lazy("Выполняется")
        COMPLETED = "completed", gettext_lazy("Завершён")
        FAILED = "failed", gettext_lazy("Ошибка")
        CANCELLED = "cancelled", gettext_lazy("Отменён")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    lab_session = models.ForeignKey(
        LabSession,
        on_delete=models.CASCADE,
        related_name="runs",
        verbose_name=gettext_lazy("Сессия"),
    )
    dataset = models.ForeignKey(
        LabDataset,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="runs",
        verbose_name=gettext_lazy("Датасет"),
    )
    uploaded_video = models.ForeignKey(
        "cv.UploadedVideo",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_runs",
        verbose_name=gettext_lazy("Видео"),
    )
    model_version = models.ForeignKey(
        "cv.ModelVersion",
        on_delete=models.PROTECT,
        related_name="lab_runs",
        verbose_name=gettext_lazy("Модель"),
    )
    inference_run = models.ForeignKey(
        "cv.InferenceRun",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_runs",
        verbose_name=gettext_lazy("Запись инференса"),
    )
    kind = models.CharField(
        gettext_lazy("Тип"), max_length=30, choices=Kind.choices, default=Kind.OFFLINE_DATASET
    )
    params_json = models.JSONField(
        gettext_lazy("Параметры"),
        default=dict,
        blank=True,
        help_text='{"conf_threshold": 0.25, "iou_threshold": 0.45, "frame_skip": 1, "iou_for_eval": 0.5}',
    )
    status = models.CharField(
        gettext_lazy("Статус"), max_length=20, choices=Status.choices, default=Status.PENDING
    )
    progress_pct = models.PositiveSmallIntegerField(gettext_lazy("Прогресс, %"), default=0)
    started_at = models.DateTimeField(gettext_lazy("Старт"), null=True, blank=True)
    finished_at = models.DateTimeField(gettext_lazy("Финиш"), null=True, blank=True)
    error_message = models.TextField(gettext_lazy("Сообщение об ошибке"), blank=True)
    celery_task_id = models.CharField("Celery task id", max_length=100, blank=True)
    mlflow_run_id = models.CharField("MLflow run id", max_length=100, blank=True)
    summary_json = models.JSONField(
        gettext_lazy("Сводка"),
        default=dict,
        blank=True,
        help_text=gettext_lazy("Готовая сводка для дашборда: mAP, P, R, FPS p50, CPU%, RAM MB, и т.д."),
    )
    created_at = models.DateTimeField(gettext_lazy("Создан"), auto_now_add=True)
    updated_at = models.DateTimeField(gettext_lazy("Обновлён"), auto_now=True)

    class Meta:
        verbose_name = gettext_lazy("Прогон лаборатории")
        verbose_name_plural = gettext_lazy("Прогоны лаборатории")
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
        verbose_name=gettext_lazy("Прогон"),
    )
    item = models.ForeignKey(
        LabDatasetItem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="predictions",
        verbose_name=gettext_lazy("Кадр"),
    )
    frame_index = models.IntegerField(gettext_lazy("Индекс кадра"), default=0)
    bbox_json = models.JSONField("bbox", default=dict)
    score = models.FloatField("Confidence", default=0.0)
    class_id = models.PositiveSmallIntegerField(gettext_lazy("Класс"), default=0)
    class_name = models.CharField(gettext_lazy("Имя класса"), max_length=100, default="object")
    latency_ms = models.FloatField(gettext_lazy("Задержка, мс"), default=0.0)
    created_at = models.DateTimeField(gettext_lazy("Создан"), auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Предсказание модели")
        verbose_name_plural = gettext_lazy("Предсказания модели")
        ordering = ["run", "frame_index", "-score"]
        indexes = [
            models.Index(fields=["run", "frame_index"], name="lab_pred_run_idx"),
            models.Index(fields=["run", "class_id"], name="lab_pred_class_idx"),
        ]

    def __str__(self):
        return gettext("{run}: кадр {frame}, оценка {score}").format(
            run=self.run_id, frame=self.frame_index, score=f"{self.score:.2f}")


class LabMetricSnapshot(models.Model):
    """Финальный снимок метрик одного типа (detection|counting|technical|behavioral).

    Один LabRun → несколько снимков (по одному на каждую категорию). Данные
    хранятся в JSON в формате, готовом для plotly.js без доп. обработки.
    """

    class Kind(models.TextChoices):
        DETECTION = "detection", gettext_lazy("Метрики детекции")
        COUNTING = "counting", gettext_lazy("Метрики подсчёта")
        TECHNICAL = "technical", gettext_lazy("Технические метрики")
        BEHAVIORAL = "behavioral", gettext_lazy("Поведенческие метрики")
        IMAGE_COUNTING = "image_counting", gettext_lazy("Подсчёт по кадрам")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(
        LabRun,
        on_delete=models.CASCADE,
        related_name="metrics",
        verbose_name=gettext_lazy("Прогон"),
    )
    kind = models.CharField(gettext_lazy("Тип"), max_length=20, choices=Kind.choices)
    data_json = models.JSONField(gettext_lazy("Данные"), default=dict)
    created_at = models.DateTimeField(gettext_lazy("Создан"), auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Метрики прогона")
        verbose_name_plural = gettext_lazy("Метрики прогона")
        ordering = ["run", "kind"]
        constraints = [
            models.UniqueConstraint(fields=["run", "kind"], name="lab_metric_uniq"),
        ]

    def __str__(self):
        return gettext("{kind}: {run}").format(kind=self.get_kind_display(), run=self.run)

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
# Live-сессии с камер
# ---------------------------------------------------------------------------
class LabLiveSession(models.Model):
    """Live-сессия: подключение к камере + инференс + SSE-телеметрия."""

    class Status(models.TextChoices):
        PENDING = "pending", gettext_lazy("Ожидает запуска")
        RUNNING = "running", gettext_lazy("Идёт")
        STOPPED = "stopped", gettext_lazy("Остановлена")
        FAILED = "failed", gettext_lazy("Ошибка")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    lab_session = models.ForeignKey(
        LabSession,
        on_delete=models.CASCADE,
        related_name="live_sessions",
        verbose_name=gettext_lazy("Сессия"),
    )
    camera = models.ForeignKey(
        "cameras.CameraDevice",
        on_delete=models.PROTECT,
        related_name="lab_live_sessions",
        verbose_name=gettext_lazy("Камера"),
    )
    model_version = models.ForeignKey(
        "cv.ModelVersion",
        on_delete=models.PROTECT,
        related_name="lab_live_sessions",
        verbose_name=gettext_lazy("Модель"),
    )
    status = models.CharField(
        gettext_lazy("Статус"), max_length=20, choices=Status.choices, default=Status.PENDING
    )
    duration_sec_target = models.PositiveIntegerField(gettext_lazy("Длительность, сек"), default=60)
    params_json = models.JSONField(gettext_lazy("Параметры"), default=dict, blank=True)
    summary_json = models.JSONField(gettext_lazy("Сводка по итогам"), default=dict, blank=True)
    started_at = models.DateTimeField(gettext_lazy("Старт"), null=True, blank=True)
    stopped_at = models.DateTimeField(gettext_lazy("Стоп"), null=True, blank=True)
    error_message = models.TextField(gettext_lazy("Ошибка"), blank=True)
    celery_task_id = models.CharField("Celery task id", max_length=100, blank=True)
    created_at = models.DateTimeField(gettext_lazy("Создана"), auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Сессия лаборатории в реальном времени")
        verbose_name_plural = gettext_lazy("Сессии лаборатории в реальном времени")
        ordering = ["-created_at"]

    def __str__(self):
        return gettext("Реальное время: {camera} + {model}").format(camera=self.camera, model=self.model_version)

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
    ts = models.DateTimeField(gettext_lazy("Время"), auto_now_add=True, db_index=True)
    fps_instant = models.FloatField("FPS", default=0.0)
    latency_ms = models.FloatField(gettext_lazy("Задержка, мс"), default=0.0)
    num_detections = models.PositiveIntegerField(gettext_lazy("Число детекций"), default=0)
    avg_confidence = models.FloatField("Avg confidence", default=0.0)
    cpu_pct = models.FloatField("CPU, %", default=0.0)
    gpu_pct = models.FloatField("GPU, %", null=True, blank=True)
    mem_mb = models.FloatField(gettext_lazy("RAM, МБ"), default=0.0)
    vram_mb = models.FloatField(gettext_lazy("VRAM, МБ"), null=True, blank=True)

    class Meta:
        verbose_name = "Live tick"
        verbose_name_plural = "Live ticks"
        ordering = ["live_session", "ts"]
        indexes = [
            models.Index(fields=["live_session", "-ts"], name="lab_tick_session_idx"),
        ]


# ---------------------------------------------------------------------------
# Дообучение модели
# ---------------------------------------------------------------------------

    def __str__(self):
        return gettext("{session} в {time}: детекций — {count}").format(
            session=self.live_session_id, time=f"{self.ts:%H:%M:%S}", count=self.num_detections)


class LabTrainingJob(models.Model):
    """Задача дообучения YOLO-модели на размеченном LabDataset."""

    class Status(models.TextChoices):
        PENDING = "pending", gettext_lazy("В очереди")
        RUNNING = "running", gettext_lazy("Идёт обучение")
        COMPLETED = "completed", gettext_lazy("Завершено")
        FAILED = "failed", gettext_lazy("Ошибка")
        CANCELLED = "cancelled", gettext_lazy("Отменено")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    lab_session = models.ForeignKey(
        LabSession,
        on_delete=models.CASCADE,
        related_name="training_jobs",
        verbose_name=gettext_lazy("Сессия"),
    )
    base_model_version = models.ForeignKey(
        "cv.ModelVersion",
        on_delete=models.PROTECT,
        related_name="lab_training_jobs_as_base",
        verbose_name=gettext_lazy("Базовая модель"),
    )
    output_model_version = models.ForeignKey(
        "cv.ModelVersion",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_training_jobs_as_output",
        verbose_name=gettext_lazy("Новая модель (результат)"),
    )
    dataset = models.ForeignKey(
        LabDataset,
        on_delete=models.PROTECT,
        related_name="training_jobs",
        verbose_name=gettext_lazy("Датасет"),
    )
    params_json = models.JSONField(
        gettext_lazy("Параметры"),
        default=dict,
        blank=True,
        help_text='{"epochs": 20, "batch_size": 16, "imgsz": 640, "lr": 0.01, "augment": true}',
    )
    status = models.CharField(
        gettext_lazy("Статус"), max_length=20, choices=Status.choices, default=Status.PENDING
    )
    progress_pct = models.PositiveSmallIntegerField(gettext_lazy("Прогресс, %"), default=0)
    current_epoch = models.PositiveIntegerField(gettext_lazy("Текущая эпоха"), default=0)
    best_metrics_json = models.JSONField(gettext_lazy("Лучшие метрики"), default=dict, blank=True)
    started_at = models.DateTimeField(gettext_lazy("Старт"), null=True, blank=True)
    finished_at = models.DateTimeField(gettext_lazy("Финиш"), null=True, blank=True)
    error_message = models.TextField(gettext_lazy("Ошибка"), blank=True)
    celery_task_id = models.CharField("Celery task id", max_length=100, blank=True)
    mlflow_run_id = models.CharField("MLflow run id", max_length=100, blank=True)
    log_path = models.CharField(gettext_lazy("Путь к логам"), max_length=512, blank=True)
    created_at = models.DateTimeField(gettext_lazy("Создан"), auto_now_add=True)
    updated_at = models.DateTimeField(gettext_lazy("Обновлён"), auto_now=True)

    class Meta:
        verbose_name = gettext_lazy("Задача дообучения")
        verbose_name_plural = gettext_lazy("Задачи дообучения")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["lab_session", "-created_at"], name="lab_train_session_idx"),
            models.Index(fields=["status"], name="lab_train_status_idx"),
        ]

    def __str__(self):
        return gettext("Дообучение {model} → {status}").format(
            model=self.base_model_version, status=self.get_status_display())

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
        verbose_name=gettext_lazy("Задача"),
    )
    epoch = models.PositiveIntegerField(gettext_lazy("Эпоха"), default=0)
    train_loss = models.FloatField("Train loss", null=True, blank=True)
    val_loss = models.FloatField("Val loss", null=True, blank=True)
    map_50 = models.FloatField("mAP@0.5", null=True, blank=True)
    map_50_95 = models.FloatField("mAP@[.5:.95]", null=True, blank=True)
    lr = models.FloatField("Learning rate", null=True, blank=True)
    extra_json = models.JSONField(gettext_lazy("Доп. данные"), default=dict, blank=True)
    created_at = models.DateTimeField(gettext_lazy("Время"), auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Метрика эпохи обучения")
        verbose_name_plural = gettext_lazy("Метрики обучения")
        ordering = ["job", "epoch"]
        constraints = [
            models.UniqueConstraint(fields=["job", "epoch"], name="lab_train_metric_uniq"),
        ]

    def __str__(self):
        return gettext("{job}: эпоха {epoch}").format(job=self.job_id, epoch=self.epoch)

