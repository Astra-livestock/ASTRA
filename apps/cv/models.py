"""
Модели CV-подсистемы.

Содержит:
    1. ModelVersion — реестр ML-моделей (detection / segmentation / tracking /
       health_scoring / point_cloud_reconstruction).
    2. InferenceRun — лог запуска инференса для аудита и воспроизводимости.
    3. CountingSession — сессия подсчёта животных через зону/линию.
    4. CountingEvent — событие пересечения линии (пер animal track).
    5. CountingCorrection — ручная корректировка результата подсчёта.
    6. HealthAssessment — оценка состояния здоровья/упитанности 1-5.
    7. HealthAssessmentEvidence — признаки, обоснование оценки.

Все объекты привязаны к Tenant и подчиняются correction policy:
    - Иммутабельные результаты (CountingEvent, HealthAssessment) нельзя
      редактировать после создания. Изменения — через CountingCorrection
      и HealthAssessment.manual_override.
"""
from __future__ import annotations

import uuid

from django.core.exceptions import ValidationError
from django.db import models
from simple_history.models import HistoricalRecords


# ---------------------------------------------------------------------------
# ModelVersion — реестр моделей.
# ---------------------------------------------------------------------------
class ModelVersion(models.Model):
    """
    Метаданные ML-модели: задача, версия, путь к весам, метрики, статус.
    """

    class Task(models.TextChoices):
        DETECTION = "detection", "Детекция"
        SEGMENTATION = "segmentation", "Сегментация"
        TRACKING = "tracking", "Tracking"
        HEALTH_SCORING = "health_scoring", "Оценка состояния (BCS 1-5)"
        POINT_CLOUD_RECONSTRUCTION = "point_cloud_reconstruction", "Реконструкция облака точек"
        COUNTING = "counting", "Подсчёт"

    class Status(models.TextChoices):
        DRAFT = "draft", "Черновик"
        VALIDATED = "validated", "Прошла валидацию"
        PRODUCTION = "production", "В продакшене"
        DEPRECATED = "deprecated", "Устарела"

    class Device(models.TextChoices):
        CPU = "cpu", "CPU"
        CUDA = "cuda", "CUDA (NVIDIA GPU)"
        TENSORRT = "tensorrt", "TensorRT (Jetson)"
        OPENVINO = "openvino", "OpenVINO"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField("Название", max_length=200)
    task = models.CharField("Задача", max_length=40, choices=Task.choices)
    version = models.CharField(
        "Версия",
        max_length=50,
        help_text='SemVer: "1.2.0" или коммит "abc1234".',
    )
    framework = models.CharField(
        "Фреймворк",
        max_length=50,
        blank=True,
        help_text='Напр. "pytorch", "onnx", "tensorrt", "open3d", "heuristic".',
    )
    weights_path = models.CharField(
        "Путь к весам",
        max_length=1024,
        blank=True,
        help_text="Относительно MEDIA_ROOT/S3_BUCKET. Пусто → встроенный baseline.",
    )
    device = models.CharField("Устройство", max_length=20, choices=Device.choices, default=Device.CPU)
    config_json = models.JSONField(
        "Конфигурация",
        default=dict,
        blank=True,
        help_text="Гиперпараметры, NMS thresholds, классы, и т.д.",
    )
    metrics_json = models.JSONField(
        "Метрики (реально измеренные)",
        default=dict,
        blank=True,
        help_text="mAP, F1, MAE — только если измерены на валидационном наборе.",
    )
    dataset_version = models.CharField("Версия датасета", max_length=100, blank=True)
    status = models.CharField("Статус", max_length=20, choices=Status.choices, default=Status.DRAFT)
    is_baseline = models.BooleanField(
        "Эвристический baseline",
        default=False,
        help_text="True → не обученная модель, а правило. Не выдавать за production.",
    )
    notes = models.TextField("Заметки", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Версия модели"
        verbose_name_plural = "Версии моделей"
        ordering = ["task", "name", "-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["name", "version"], name="modelversion_unique_name_version"),
        ]

    def __str__(self):
        return f"{self.name}@{self.version} ({self.get_task_display()})"


# ---------------------------------------------------------------------------
# InferenceRun — аудит-лог запуска инференса.
# ---------------------------------------------------------------------------
class InferenceRun(models.Model):
    """
    Каждый запуск инференса логируется: какой моделью, какие входы,
    какой результат, сколько времени заняло. Используется для аудита и
    воспроизводимости.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "В очереди"
        RUNNING = "running", "Выполняется"
        SUCCESS = "success", "Успех"
        FAILED = "failed", "Ошибка"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="inference_runs",
        verbose_name="Хозяйство",
    )
    model_version = models.ForeignKey(
        ModelVersion,
        on_delete=models.PROTECT,
        related_name="runs",
        verbose_name="Версия модели",
    )

    # Входные данные (опциональные FK)
    session = models.ForeignKey(
        "cameras.CameraSession",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="inference_runs",
        verbose_name="Сессия съёмки",
    )
    source_capture = models.ForeignKey(
        "cameras.Capture",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="inference_runs",
        verbose_name="Входной снимок",
    )
    source_point_cloud = models.ForeignKey(
        "cameras.PointCloud",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="inference_runs",
        verbose_name="Входное облако точек",
    )

    status = models.CharField("Статус", max_length=20, choices=Status.choices, default=Status.PENDING)
    started_at = models.DateTimeField("Старт", null=True, blank=True)
    finished_at = models.DateTimeField("Финиш", null=True, blank=True)
    duration_ms = models.PositiveIntegerField("Длительность (мс)", null=True, blank=True)
    device = models.CharField("Устройство", max_length=20, blank=True)
    input_params = models.JSONField("Параметры входа", default=dict, blank=True)
    result_json = models.JSONField("Результат", default=dict, blank=True)
    error_message = models.TextField("Сообщение об ошибке", blank=True)
    initiated_by = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="inference_runs",
        verbose_name="Инициатор",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Запуск инференса"
        verbose_name_plural = "Запуски инференса"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "model_version", "-created_at"], name="ir_tenant_mv_idx"),
            models.Index(fields=["tenant", "status"], name="ir_tenant_status_idx"),
        ]

    def __str__(self):
        return f"InferenceRun {self.model_version} [{self.get_status_display()}]"


# ---------------------------------------------------------------------------
# CountingSession — сессия подсчёта животных.
# ---------------------------------------------------------------------------
class CountingSession(models.Model):
    """
    Сессия подсчёта прохода животных через зону или линию.

    Жизненный цикл: draft → running → completed (corrected_count финализирован).
    raw_count — что насчитал алгоритм; corrected_count — что подтвердил оператор.
    """

    class Direction(models.TextChoices):
        INTO_PEN = "into_pen", "В загон"
        OUT_OF_PEN = "out_of_pen", "Из загона"
        BOTH = "both", "Двухсторонний счёт"
        UNKNOWN = "unknown", "Неизвестно"

    class Status(models.TextChoices):
        DRAFT = "draft", "Черновик"
        RUNNING = "running", "Идёт подсчёт"
        AWAITING_REVIEW = "awaiting_review", "Ожидает проверки"
        COMPLETED = "completed", "Завершена"
        CANCELLED = "cancelled", "Отменена"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="counting_sessions",
        verbose_name="Хозяйство",
    )
    camera = models.ForeignKey(
        "cameras.CameraDevice",
        on_delete=models.PROTECT,
        related_name="counting_sessions",
        verbose_name="Камера",
    )
    camera_session = models.OneToOneField(
        "cameras.CameraSession",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="counting_session",
        verbose_name="Сессия съёмки",
    )
    species = models.ForeignKey(
        "core.Species",
        on_delete=models.PROTECT,
        related_name="counting_sessions",
        verbose_name="Вид",
    )
    location = models.ForeignKey(
        "core.Location",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="counting_sessions",
        verbose_name="Локация",
    )
    target_group = models.ForeignKey(
        "core.HousingGroup",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="counting_sessions_as_target",
        verbose_name="Целевая группа",
    )

    direction = models.CharField(
        "Направление",
        max_length=20,
        choices=Direction.choices,
        default=Direction.INTO_PEN,
    )
    status = models.CharField("Статус", max_length=20, choices=Status.choices, default=Status.DRAFT)

    zone_config = models.JSONField(
        "Конфигурация зоны",
        default=dict,
        blank=True,
        help_text='Линия/полигон: {"line": [[x1,y1],[x2,y2]], "frame_size": [W,H]} или {"polygon": [...]}',
    )

    raw_count_in = models.IntegerField("Сырое: вошло", default=0)
    raw_count_out = models.IntegerField("Сырое: вышло", default=0)
    corrected_count_in = models.IntegerField("После корректировки: вошло", null=True, blank=True)
    corrected_count_out = models.IntegerField("После корректировки: вышло", null=True, blank=True)
    confidence = models.FloatField("Уверенность алгоритма", null=True, blank=True)

    started_at = models.DateTimeField("Старт", null=True, blank=True)
    finished_at = models.DateTimeField("Финиш", null=True, blank=True)
    operator = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="counting_sessions",
        verbose_name="Оператор",
    )
    reviewer = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviewed_counting_sessions",
        verbose_name="Проверил",
    )

    model_version = models.ForeignKey(
        ModelVersion,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="counting_sessions",
        verbose_name="Версия модели",
    )

    notes = models.TextField("Примечания", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = "Сессия подсчёта"
        verbose_name_plural = "Сессии подсчёта"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "status", "-created_at"], name="cs_tenant_status_idx"),
            models.Index(fields=["tenant", "camera"], name="cs_tenant_cam_idx"),
        ]

    def __str__(self):
        return f"Counting {self.species.name} {self.created_at:%Y-%m-%d %H:%M}"

    def clean(self):
        super().clean()
        for field_name in ("camera", "camera_session", "location", "target_group"):
            obj = getattr(self, field_name, None)
            if obj is None:
                continue
            if getattr(obj, "tenant_id", None) != self.tenant_id:
                raise ValidationError({field_name: f"{field_name} принадлежит другому хозяйству."})

    @property
    def effective_count_in(self) -> int:
        return self.corrected_count_in if self.corrected_count_in is not None else self.raw_count_in

    @property
    def effective_count_out(self) -> int:
        return self.corrected_count_out if self.corrected_count_out is not None else self.raw_count_out

    @property
    def net_count(self) -> int:
        """Чистый прирост в загоне: вошло − вышло."""
        return self.effective_count_in - self.effective_count_out


# ---------------------------------------------------------------------------
# CountingEvent — событие пересечения линии/зоны (per track).
# ---------------------------------------------------------------------------
class CountingEvent(models.Model):
    """
    Иммутабельное событие: одно животное пересекло линию в определённом
    направлении. Накапливаются в течение CountingSession.
    """

    class Direction(models.TextChoices):
        IN = "in", "Вошло"
        OUT = "out", "Вышло"
        REJECTED = "rejected", "Отклонено (низкая уверенность)"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="counting_events",
        verbose_name="Хозяйство",
    )
    session = models.ForeignKey(
        CountingSession,
        on_delete=models.PROTECT,
        related_name="events",
        verbose_name="Сессия",
    )
    direction = models.CharField("Направление", max_length=20, choices=Direction.choices)
    track_id = models.CharField("ID трека", max_length=50, blank=True)
    confidence = models.FloatField("Уверенность", default=0.0)
    bbox_json = models.JSONField("Bounding box", default=dict, blank=True)
    frame_capture = models.ForeignKey(
        "cameras.Capture",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="counting_events",
        verbose_name="Кадр",
    )
    occurred_at = models.DateTimeField("Время события", db_index=True)
    is_corrected_out = models.BooleanField(
        "Исключено корректировкой",
        default=False,
        help_text="True → событие не учитывается в corrected_count.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Событие подсчёта"
        verbose_name_plural = "События подсчёта"
        ordering = ["occurred_at"]
        indexes = [
            models.Index(fields=["session", "direction"], name="ce_session_dir_idx"),
            models.Index(fields=["tenant", "-occurred_at"], name="ce_tenant_time_idx"),
        ]

    def __str__(self):
        return f"{self.get_direction_display()} @ {self.occurred_at:%H:%M:%S}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            allowed = kwargs.pop("_allow_update", False)
            if not allowed:
                original = CountingEvent.objects.filter(pk=self.pk).only(
                    "direction", "track_id", "confidence", "occurred_at",
                ).first()
                if original is not None:
                    for f in ("direction", "track_id", "confidence", "occurred_at"):
                        if getattr(original, f) != getattr(self, f):
                            raise ValueError(
                                f"Поле {f} в CountingEvent иммутабельно.",
                            )
        super().save(*args, **kwargs)


# ---------------------------------------------------------------------------
# CountingCorrection — ручная корректировка результата подсчёта.
# ---------------------------------------------------------------------------
class CountingCorrection(models.Model):
    """
    Ручная корректировка: оператор подтвердил или изменил raw_count.
    Хранится audit trail: до/после, кто, когда, почему.
    """

    class Reason(models.TextChoices):
        FALSE_POSITIVE = "false_positive", "Ложное срабатывание"
        MISSED = "missed", "Пропуск (модель не заметила)"
        DOUBLE_COUNT = "double_count", "Двойной учёт"
        OCCLUSION = "occlusion", "Перекрытие"
        WRONG_DIRECTION = "wrong_direction", "Неверное направление"
        OTHER = "other", "Другое"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="counting_corrections",
        verbose_name="Хозяйство",
    )
    session = models.ForeignKey(
        CountingSession,
        on_delete=models.PROTECT,
        related_name="corrections",
        verbose_name="Сессия",
    )
    target_event = models.ForeignKey(
        CountingEvent,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="corrections",
        verbose_name="Целевое событие",
    )

    before_count_in = models.IntegerField("Было: вошло")
    before_count_out = models.IntegerField("Было: вышло")
    after_count_in = models.IntegerField("Стало: вошло")
    after_count_out = models.IntegerField("Стало: вышло")

    reason = models.CharField("Причина", max_length=30, choices=Reason.choices)
    note = models.TextField("Комментарий", blank=True)
    corrected_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="counting_corrections",
        verbose_name="Кто скорректировал",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Корректировка подсчёта"
        verbose_name_plural = "Корректировки подсчёта"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_reason_display()} {self.created_at:%Y-%m-%d %H:%M}"

    def save(self, *args, **kwargs):
        # Иммутабельно: разрешён только INSERT (когда объект новый).
        if not self._state.adding:
            raise ValueError("CountingCorrection иммутабельна (audit trail).")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Удаление CountingCorrection запрещено (audit trail).")


# ---------------------------------------------------------------------------
# HealthAssessment — оценка состояния здоровья/упитанности 1-5.
# ---------------------------------------------------------------------------
class HealthAssessment(models.Model):
    """
    Оценка состояния животного по шкале 1-5 (упитанность / визуальное
    состояние). НЕ медицинский диагноз — это операционный сигнал.

    Поля:
        score (1-5): целое.
        confidence (0..1): уверенность алгоритма.
        explanation (RU): человекочитаемое объяснение.
        evidence_json: структурированные признаки (выпуклость рёбер, тазовая
            область, угол плеча, состояние шерсти, и т.д.).
        manual_override: True → оценка скорректирована экспертом.

    Иммутабельность: один HealthAssessment создаётся один раз и далее не
    меняется. Если эксперт не согласен → создаётся новый с manual_override=True
    и ссылкой parent_assessment.
    """

    class Source(models.TextChoices):
        MODEL = "model", "Модель"
        BASELINE_HEURISTIC = "baseline_heuristic", "Эвристический baseline"
        MANUAL = "manual", "Ручная оценка"
        MANUAL_OVERRIDE = "manual_override", "Ручная корректировка"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="health_assessments",
        verbose_name="Хозяйство",
    )
    species = models.ForeignKey(
        "core.Species",
        on_delete=models.PROTECT,
        related_name="health_assessments",
        verbose_name="Вид",
    )
    animal = models.ForeignKey(
        "core.Animal",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="health_assessments",
        verbose_name="Животное",
    )
    unknown_animal_ref = models.CharField(
        "Ссылка на неизвестное животное",
        max_length=100,
        blank=True,
        help_text="Если animal=NULL, идентификатор (track_id, серийник снимка) для связи.",
    )

    source_capture = models.ForeignKey(
        "cameras.Capture",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="health_assessments",
        verbose_name="Исходный снимок",
    )
    source_point_cloud = models.ForeignKey(
        "cameras.PointCloud",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="health_assessments",
        verbose_name="Исходное облако точек",
    )
    session = models.ForeignKey(
        "cameras.CameraSession",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="health_assessments",
        verbose_name="Сессия",
    )
    inference_run = models.ForeignKey(
        InferenceRun,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="health_assessments",
        verbose_name="Запуск инференса",
    )

    score = models.PositiveSmallIntegerField(
        "Оценка (1-5)",
        help_text="1 — крайне худое, 5 — ожирение. Видо-специфично.",
    )
    confidence = models.FloatField("Уверенность (0..1)", null=True, blank=True)
    explanation = models.TextField(
        "Объяснение",
        help_text="Человекочитаемое обоснование оценки на русском языке.",
    )
    evidence_json = models.JSONField(
        "Признаки",
        default=dict,
        blank=True,
        help_text="Структурированные признаки: visible_ribs, hip_bones, coat_condition, posture, etc.",
    )

    source = models.CharField("Источник", max_length=30, choices=Source.choices, default=Source.MODEL)
    model_version = models.ForeignKey(
        ModelVersion,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="health_assessments",
        verbose_name="Версия модели",
    )

    manual_override = models.BooleanField("Ручная корректировка", default=False)
    parent_assessment = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="overrides",
        verbose_name="Корректирует",
    )

    reviewer = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="health_assessments_reviewed",
        verbose_name="Эксперт",
    )
    reviewer_comment = models.TextField("Комментарий эксперта", blank=True)
    assessed_at = models.DateTimeField("Время оценки", db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    is_effective = models.BooleanField(
        "Актуальная",
        default=True,
        db_index=True,
        help_text="False если оценка заменена manual_override → создан новый assessment.",
    )

    history = HistoricalRecords()

    class Meta:
        verbose_name = "Оценка состояния"
        verbose_name_plural = "Оценки состояния"
        ordering = ["-assessed_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(score__gte=1) & models.Q(score__lte=5),
                name="health_score_1_to_5",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "animal", "-assessed_at"], name="ha_animal_idx"),
            models.Index(fields=["tenant", "species", "-assessed_at"], name="ha_species_idx"),
        ]

    def __str__(self):
        target = self.animal or self.unknown_animal_ref or "unknown"
        return f"BCS={self.score} for {target} ({self.species.code})"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            allowed = kwargs.pop("_allow_update", False)
            if not allowed:
                # Разрешаем только изменение is_effective (для устаревания через override).
                original = HealthAssessment.objects.filter(pk=self.pk).only(
                    "score", "explanation", "evidence_json", "source", "animal_id",
                ).first()
                if original is not None:
                    for f in ("score", "explanation", "evidence_json", "source", "animal_id"):
                        if getattr(original, f) != getattr(self, f):
                            raise ValueError(
                                f"Поле {f} в HealthAssessment иммутабельно. "
                                "Создайте новый assessment с manual_override=True.",
                            )
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if not 1 <= self.score <= 5:
            raise ValidationError({"score": "Оценка должна быть от 1 до 5."})
        if not self.animal and not self.unknown_animal_ref:
            raise ValidationError(
                "Должно быть указано животное или unknown_animal_ref.",
            )
        if self.confidence is not None and not 0.0 <= self.confidence <= 1.0:
            raise ValidationError({"confidence": "Уверенность должна быть в диапазоне [0..1]."})
        for field_name in ("animal", "source_capture", "source_point_cloud", "session"):
            obj = getattr(self, field_name, None)
            if obj is None:
                continue
            if getattr(obj, "tenant_id", None) != self.tenant_id:
                raise ValidationError({field_name: f"{field_name} принадлежит другому хозяйству."})

    def delete(self, *args, **kwargs):
        raise ValueError("Удаление HealthAssessment запрещено.")


# ---------------------------------------------------------------------------
# UploadedVideo — загруженное оператором видео для обработки моделью.
# ---------------------------------------------------------------------------
def _uploaded_video_path(instance, filename):
    """media/<CV_UPLOADED_VIDEOS_DIR>/<tenant>/<id>/<filename>."""
    from django.conf import settings as dj_settings

    base_dir = getattr(dj_settings, "CV_UPLOADED_VIDEOS_DIR", "cv_uploaded_videos")
    safe_name = "".join(c for c in filename if c.isalnum() or c in "._-") or "video.mp4"
    return f"{base_dir}/{instance.tenant_id}/{instance.id}/{safe_name}"


class UploadedVideo(models.Model):
    """
    Видеофайл, загруженный пользователем для прогона CV-моделью (offline).

    Сохраняем сырое видео в `media/cv_uploaded_videos/<tenant>/<id>/`. После
    обработки в `result_json` появляется суммарная статистика; полный список
    событий ведётся через CountingSession (FK `counting_session`) — переиспользуем
    существующую модель, чтобы не дублировать логику корректировки/аудита.

    FSM: pending → extracting → inferring → completed | failed | cancelled.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Ожидает обработки"
        EXTRACTING = "extracting", "Извлекаются кадры"
        INFERRING = "inferring", "Идёт инференс"
        COMPLETED = "completed", "Завершено"
        FAILED = "failed", "Ошибка"
        CANCELLED = "cancelled", "Отменено"

    class Mode(models.TextChoices):
        FAST = "fast", "Быстрый (skip = N)"
        ACCURATE = "accurate", "Точный (каждый кадр)"
        FRAME_BY_FRAME = "frame_by_frame", "Покадровый (с превью)"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="uploaded_videos",
        verbose_name="Хозяйство",
    )
    uploaded_by = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="uploaded_videos",
        verbose_name="Загрузил",
    )

    file = models.FileField(
        "Файл видео",
        upload_to=_uploaded_video_path,
        max_length=512,
    )
    original_name = models.CharField("Оригинальное имя", max_length=255, blank=True)
    size_bytes = models.BigIntegerField("Размер (байт)", default=0)
    sha256 = models.CharField("SHA-256", max_length=64, blank=True, db_index=True)
    mime_type = models.CharField("MIME", max_length=100, blank=True)
    duration_sec = models.FloatField("Длительность (сек)", null=True, blank=True)
    fps = models.FloatField("FPS оригинала", null=True, blank=True)
    width = models.IntegerField("Ширина", null=True, blank=True)
    height = models.IntegerField("Высота", null=True, blank=True)

    species = models.ForeignKey(
        "core.Species",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="uploaded_videos",
        verbose_name="Вид",
    )
    model_version = models.ForeignKey(
        ModelVersion,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="uploaded_videos",
        verbose_name="Модель",
    )
    mode = models.CharField("Режим", max_length=20, choices=Mode.choices, default=Mode.FAST)
    frame_skip = models.PositiveSmallIntegerField(
        "Шаг между кадрами",
        default=3,
        help_text="1 = обрабатывать каждый кадр; 3 = каждый третий и т.д.",
    )
    zone_config = models.JSONField(
        "Конфигурация зоны",
        default=dict,
        blank=True,
        help_text='{"line": [[x1,y1],[x2,y2]]} | {"polygon": [...]} | {"gate": {...}}',
    )
    direction = models.CharField(
        "Направление",
        max_length=20,
        choices=CountingSession.Direction.choices,
        default=CountingSession.Direction.INTO_PEN,
    )

    status = models.CharField("Статус", max_length=20, choices=Status.choices, default=Status.PENDING)
    progress_pct = models.PositiveSmallIntegerField("Прогресс, %", default=0)
    started_at = models.DateTimeField("Старт", null=True, blank=True)
    finished_at = models.DateTimeField("Финиш", null=True, blank=True)
    error_message = models.TextField("Сообщение об ошибке", blank=True)

    counting_session = models.OneToOneField(
        CountingSession,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="uploaded_video",
        verbose_name="Связанная сессия подсчёта",
    )
    result_json = models.JSONField(
        "Результат",
        default=dict,
        blank=True,
        help_text="Сводная статистика: count_in, count_out, frames_processed, fps_processed, avg_confidence.",
    )
    overlay_video_path = models.CharField(
        "Видео с overlay",
        max_length=1024,
        blank=True,
        help_text="Относительно MEDIA_ROOT. Пусто если overlay не запрашивался.",
    )
    report_pdf_path = models.CharField("Отчёт PDF", max_length=1024, blank=True)
    report_csv_path = models.CharField("Отчёт CSV", max_length=1024, blank=True)

    celery_task_id = models.CharField("Celery task ID", max_length=64, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Загруженное видео"
        verbose_name_plural = "Загруженные видео"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "status", "-created_at"], name="uv_tenant_status_idx"),
            models.Index(fields=["tenant", "-created_at"], name="uv_tenant_time_idx"),
        ]

    def __str__(self):
        return f"UploadedVideo {self.original_name or self.id} [{self.get_status_display()}]"

    def clean(self):
        super().clean()
        if self.species_id and getattr(self.species, "tenant_id", None) is not None:
            # Species у нас глобальные (tenant=None), но на всякий случай
            if self.species.tenant_id != self.tenant_id:
                raise ValidationError({"species": "Вид принадлежит другому хозяйству."})

    @property
    def is_terminal(self) -> bool:
        return self.status in {self.Status.COMPLETED, self.Status.FAILED, self.Status.CANCELLED}


# ---------------------------------------------------------------------------
# DifficultFrame — кадр, отмеченный пайплайном как «спорный» для разметки.
# ---------------------------------------------------------------------------
def _difficult_frame_path(instance, filename):
    from django.conf import settings as dj_settings

    base_dir = getattr(dj_settings, "CV_DIFFICULT_FRAMES_DIR", "cv_difficult_frames")
    safe_name = "".join(c for c in filename if c.isalnum() or c in "._-") or "frame.png"
    return f"{base_dir}/{instance.tenant_id}/{instance.id}/{safe_name}"


class DifficultFrame(models.Model):
    """
    Кадр, отложенный для разметки оператором / экспортёрa в CVAT.

    Триггерится автоматически при низкой уверенности модели, потере трека,
    спорном пересечении линии. Хранит небольшой PNG-превью + метаданные.
    Не удаляется по retention — это «учебная» история.
    """

    class Reason(models.TextChoices):
        LOW_CONFIDENCE = "low_confidence", "Низкая уверенность"
        ALL_LOW_CONFIDENCE = "all_low_confidence", "Все детектиции отброшены порогом"
        ID_SWITCH = "id_switch", "Подозрение на переключение трека"
        BBOX_OVERLAP = "bbox_overlap", "Сильное перекрытие боксов"
        OPERATOR_MARK = "operator_mark", "Отмечено оператором вручную"
        EMPTY_DETECTION = "empty_detection", "Пустой кадр (детекций нет)"
        OTHER = "other", "Другое"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="difficult_frames",
        verbose_name="Хозяйство",
    )
    uploaded_video = models.ForeignKey(
        "UploadedVideo",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="difficult_frames",
        verbose_name="Видео",
    )
    counting_session = models.ForeignKey(
        CountingSession,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="difficult_frames",
        verbose_name="Сессия подсчёта",
    )
    source_capture = models.ForeignKey(
        "cameras.Capture",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="difficult_frames",
        verbose_name="Capture",
    )
    model_version = models.ForeignKey(
        ModelVersion,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="difficult_frames",
        verbose_name="Модель, давшая результат",
    )

    frame_index = models.IntegerField("Индекс кадра", default=0)
    timestamp_sec = models.FloatField("Секунда в видео", null=True, blank=True)
    reason = models.CharField("Причина", max_length=30, choices=Reason.choices)
    confidence = models.FloatField("Макс. уверенность", null=True, blank=True)
    detections_json = models.JSONField(
        "Детектиции",
        default=list,
        blank=True,
        help_text="[{bbox, score, class_id, class_name}, ...]",
    )
    notes = models.TextField("Заметки", blank=True)

    preview_image = models.ImageField(
        "Превью",
        upload_to=_difficult_frame_path,
        null=True,
        blank=True,
        max_length=512,
        help_text="JPEG/PNG исходного кадра, опционально с overlay.",
    )

    is_reviewed = models.BooleanField("Проверено", default=False)
    reviewed_by = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviewed_difficult_frames",
        verbose_name="Проверил",
    )
    reviewed_at = models.DateTimeField("Время проверки", null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Спорный кадр"
        verbose_name_plural = "Спорные кадры"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "is_reviewed", "-created_at"], name="df_tenant_reviewed_idx"),
            models.Index(fields=["tenant", "reason"], name="df_tenant_reason_idx"),
        ]

    def __str__(self):
        return f"DifficultFrame [{self.get_reason_display()}] frame={self.frame_index}"


# ---------------------------------------------------------------------------
# HealthAssessmentEvidence — отдельный признак (опционально, для индексации).
# ---------------------------------------------------------------------------
class HealthAssessmentEvidence(models.Model):
    """
    Один наблюдаемый признак. Используется для поиска и аналитики.
    Дублирует часть evidence_json в структурированном виде.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    assessment = models.ForeignKey(
        HealthAssessment,
        on_delete=models.CASCADE,
        related_name="evidence_items",
        verbose_name="Оценка",
    )
    feature_code = models.CharField(
        "Код признака",
        max_length=50,
        help_text='Напр. "visible_ribs", "hip_bones", "coat_condition", "spine_visibility".',
    )
    feature_label = models.CharField("Признак (RU)", max_length=200)
    value_text = models.CharField("Значение", max_length=200, blank=True)
    value_numeric = models.FloatField("Число", null=True, blank=True)
    weight = models.FloatField("Вклад в оценку", null=True, blank=True)

    class Meta:
        verbose_name = "Признак оценки"
        verbose_name_plural = "Признаки оценки"
        ordering = ["assessment", "feature_code"]

    def __str__(self):
        return f"{self.feature_label}: {self.value_text or self.value_numeric}"
