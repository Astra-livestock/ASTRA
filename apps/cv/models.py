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
    8. HeadcountReconciliation — сверка подтверждённого подсчёта с учётом группы.

Все объекты привязаны к Tenant и подчиняются correction policy:
    - Иммутабельные результаты (CountingEvent, HealthAssessment) нельзя
      редактировать после создания. Изменения — через CountingCorrection
      и HealthAssessment.manual_override.
"""
from __future__ import annotations

import uuid

from django.core.exceptions import ValidationError
from django.db import models
from django.utils.translation import gettext, gettext_lazy
from simple_history.models import HistoricalRecords

from apps.core.i18n import short_datetime


# ---------------------------------------------------------------------------
# ModelVersion — реестр моделей.
# ---------------------------------------------------------------------------
class ModelVersionQuerySet(models.QuerySet):
    def visible_to(self, tenant):
        """Общие модели (tenant пуст) и модели этого хозяйства; без хозяйства — только общие."""
        own = models.Q(tenant=tenant) if tenant is not None else models.Q(pk__in=[])
        return self.filter(models.Q(tenant__isnull=True) | own)


class ModelVersion(models.Model):
    """
    Метаданные ML-модели: задача, версия, путь к весам, метрики, статус.
    """

    class Task(models.TextChoices):
        DETECTION = "detection", gettext_lazy("Детекция")
        SEGMENTATION = "segmentation", gettext_lazy("Сегментация")
        TRACKING = "tracking", "Tracking"
        HEALTH_SCORING = "health_scoring", gettext_lazy("Оценка состояния (BCS 1-5)")
        POINT_CLOUD_RECONSTRUCTION = "point_cloud_reconstruction", gettext_lazy("Реконструкция облака точек")
        COUNTING = "counting", gettext_lazy("Подсчёт")

    class Status(models.TextChoices):
        DRAFT = "draft", gettext_lazy("Черновик")
        VALIDATED = "validated", gettext_lazy("Прошла валидацию")
        PRODUCTION = "production", gettext_lazy("В продакшене")
        DEPRECATED = "deprecated", gettext_lazy("Устарела")

    class Device(models.TextChoices):
        CPU = "cpu", "CPU"
        CUDA = "cuda", "CUDA (NVIDIA GPU)"
        TENSORRT = "tensorrt", "TensorRT (Jetson)"
        OPENVINO = "openvino", "OpenVINO"

    # Общая для всех хозяйств запись допустима (tenant пуст): см. TenantFilteredSerializerMixin
    tenant_shared = True

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="model_versions",
        verbose_name=gettext_lazy("Хозяйство"),
        help_text=gettext_lazy("Пусто — общая модель для всех хозяйств; иначе модель, дообученная на данных хозяйства."),
    )
    name = models.CharField(gettext_lazy("Название"), max_length=200)
    task = models.CharField(gettext_lazy("Задача"), max_length=40, choices=Task.choices)
    version = models.CharField(
        gettext_lazy("Версия"),
        max_length=50,
        help_text=gettext_lazy('SemVer: "1.2.0" или коммит "abc1234".'),
    )
    framework = models.CharField(
        gettext_lazy("Фреймворк"),
        max_length=50,
        blank=True,
        help_text=gettext_lazy('Напр. "pytorch", "onnx", "tensorrt", "open3d", "heuristic".'),
    )
    weights_path = models.CharField(
        gettext_lazy("Путь к весам"),
        max_length=1024,
        blank=True,
        help_text=gettext_lazy("Относительно MEDIA_ROOT/S3_BUCKET. Если пусто — встроенная эвристика."),
    )
    device = models.CharField(gettext_lazy("Устройство"), max_length=20, choices=Device.choices, default=Device.CPU)
    config_json = models.JSONField(
        gettext_lazy("Конфигурация"),
        default=dict,
        blank=True,
        help_text=gettext_lazy("Гиперпараметры, NMS thresholds, классы, и т.д."),
    )
    metrics_json = models.JSONField(
        gettext_lazy("Метрики (реально измеренные)"),
        default=dict,
        blank=True,
        help_text=gettext_lazy("mAP, F1, MAE — только если измерены на валидационном наборе."),
    )
    dataset_version = models.CharField(gettext_lazy("Версия датасета"), max_length=100, blank=True)
    status = models.CharField(gettext_lazy("Статус"), max_length=20, choices=Status.choices, default=Status.DRAFT)
    is_baseline = models.BooleanField(
        gettext_lazy("Эвристика (без обучения)"),
        default=False,
        help_text=gettext_lazy("Если отмечено — это правило, а не обученная модель; не выдавайте её за рабочую."),
    )
    notes = models.TextField(gettext_lazy("Заметки"), blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ModelVersionQuerySet.as_manager()

    class Meta:
        verbose_name = gettext_lazy("Версия модели")
        verbose_name_plural = gettext_lazy("Версии моделей")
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
        PENDING = "pending", gettext_lazy("В очереди")
        RUNNING = "running", gettext_lazy("Выполняется")
        SUCCESS = "success", gettext_lazy("Успех")
        FAILED = "failed", gettext_lazy("Ошибка")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="inference_runs",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    model_version = models.ForeignKey(
        ModelVersion,
        on_delete=models.PROTECT,
        related_name="runs",
        verbose_name=gettext_lazy("Версия модели"),
    )

    # Входные данные (опциональные FK)
    session = models.ForeignKey(
        "cameras.CameraSession",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="inference_runs",
        verbose_name=gettext_lazy("Сессия съёмки"),
    )
    source_capture = models.ForeignKey(
        "cameras.Capture",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="inference_runs",
        verbose_name=gettext_lazy("Входной снимок"),
    )
    source_point_cloud = models.ForeignKey(
        "cameras.PointCloud",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="inference_runs",
        verbose_name=gettext_lazy("Входное облако точек"),
    )

    status = models.CharField(gettext_lazy("Статус"), max_length=20, choices=Status.choices, default=Status.PENDING)
    started_at = models.DateTimeField(gettext_lazy("Старт"), null=True, blank=True)
    finished_at = models.DateTimeField(gettext_lazy("Финиш"), null=True, blank=True)
    duration_ms = models.PositiveIntegerField(gettext_lazy("Длительность (мс)"), null=True, blank=True)
    device = models.CharField(gettext_lazy("Устройство"), max_length=20, blank=True)
    input_params = models.JSONField(gettext_lazy("Параметры входа"), default=dict, blank=True)
    result_json = models.JSONField(gettext_lazy("Результат"), default=dict, blank=True)
    error_message = models.TextField(gettext_lazy("Сообщение об ошибке"), blank=True)
    initiated_by = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="inference_runs",
        verbose_name=gettext_lazy("Инициатор"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Запуск инференса")
        verbose_name_plural = gettext_lazy("Запуски инференса")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "model_version", "-created_at"], name="ir_tenant_mv_idx"),
            models.Index(fields=["tenant", "status"], name="ir_tenant_status_idx"),
        ]

    def __str__(self):
        return gettext("Запуск инференса {model} [{status}]").format(
            model=self.model_version, status=self.get_status_display())


# ---------------------------------------------------------------------------
# CountingSession — сессия подсчёта животных.
# ---------------------------------------------------------------------------
class CountingSession(models.Model):
    """
    Сессия подсчёта прохода животных через зону или линию.

    Жизненный цикл:
        draft → running → awaiting_review → completed (подтверждено или исправлено)
                                          ↘ cancelled (отклонено проверяющим)
    raw_count — предварительный результат алгоритма, после записи не меняется;
    corrected_count — значение, принятое человеком. Каждое решение проверки
    оставляет неизменяемую запись CountingCorrection (кто, когда, было/стало,
    причина). Учётным результат считается только при is_confirmed.
    """

    class Direction(models.TextChoices):
        INTO_PEN = "into_pen", gettext_lazy("В загон")
        OUT_OF_PEN = "out_of_pen", gettext_lazy("Из загона")
        BOTH = "both", gettext_lazy("Двухсторонний счёт")
        UNKNOWN = "unknown", gettext_lazy("Неизвестно")

    class Status(models.TextChoices):
        DRAFT = "draft", gettext_lazy("Черновик")
        RUNNING = "running", gettext_lazy("Идёт подсчёт")
        AWAITING_REVIEW = "awaiting_review", gettext_lazy("Ожидает проверки")
        COMPLETED = "completed", gettext_lazy("Завершена")
        CANCELLED = "cancelled", gettext_lazy("Отменена")

    class ReviewOutcome(models.TextChoices):
        CONFIRMED_UNCHANGED = "confirmed_unchanged", gettext_lazy("Подтверждено без изменений")
        CORRECTED = "corrected", gettext_lazy("Исправлено оператором")
        REJECTED = "rejected", gettext_lazy("Отклонено")

    class DetectorKind(models.TextChoices):
        MODEL = "model", gettext_lazy("Обученная модель")
        HEURISTIC = "heuristic", gettext_lazy("Эвристика (демонстрация)")

    class Purpose(models.TextChoices):
        """Что считали: от этого зависит, с чем сравнивать подтверждённый результат."""
        FULL_RECOUNT = "full_recount", gettext_lazy("Пересчёт всей группы")
        MOVEMENT = "movement", gettext_lazy("Перемещение части животных")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="counting_sessions",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    camera = models.ForeignKey(
        "cameras.CameraDevice",
        on_delete=models.PROTECT,
        related_name="counting_sessions",
        verbose_name=gettext_lazy("Камера"),
    )
    camera_session = models.OneToOneField(
        "cameras.CameraSession",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="counting_session",
        verbose_name=gettext_lazy("Сессия съёмки"),
    )
    species = models.ForeignKey(
        "core.Species",
        on_delete=models.PROTECT,
        related_name="counting_sessions",
        verbose_name=gettext_lazy("Вид"),
    )
    location = models.ForeignKey(
        "core.Location",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="counting_sessions",
        verbose_name=gettext_lazy("Локация"),
    )
    target_group = models.ForeignKey(
        "core.HousingGroup",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="counting_sessions_as_target",
        verbose_name=gettext_lazy("Целевая группа"),
    )
    purpose = models.CharField(
        gettext_lazy("Цель подсчёта"),
        max_length=20,
        choices=Purpose.choices,
        default=Purpose.FULL_RECOUNT,
        help_text=gettext_lazy(
            "Пересчёт всей группы сверяется с поголовьем по учёту; при перемещении части животных "
            "результат сравнивается только с ожидаемым числом, если оно указано."
        ),
    )
    expected_count = models.PositiveIntegerField(
        gettext_lazy("Ожидаемое число"),
        null=True,
        blank=True,
        help_text=gettext_lazy("Сколько животных оператор собирался провести через линию (для перемещения части группы)."),
    )
    recorded_at = models.DateTimeField(
        gettext_lazy("Время съёмки"),
        null=True,
        blank=True,
        help_text=gettext_lazy(
            "Когда животные проходили перед камерой. С поголовьем по учёту на этот момент сверяется "
            "подтверждённый пересчёт; если не указано — время начала сессии."
        ),
    )

    direction = models.CharField(
        gettext_lazy("Направление"),
        max_length=20,
        choices=Direction.choices,
        default=Direction.INTO_PEN,
    )
    status = models.CharField(gettext_lazy("Статус"), max_length=20, choices=Status.choices, default=Status.DRAFT)

    zone_config = models.JSONField(
        gettext_lazy("Конфигурация зоны"),
        default=dict,
        blank=True,
        help_text=gettext_lazy('Линия/полигон: {"line": [[x1,y1],[x2,y2]], "frame_size": [W,H]} или {"polygon": [...]}'),
    )

    raw_count_in = models.IntegerField(gettext_lazy("Сырое: вошло"), default=0)
    raw_count_out = models.IntegerField(gettext_lazy("Сырое: вышло"), default=0)
    corrected_count_in = models.IntegerField(gettext_lazy("После корректировки: вошло"), null=True, blank=True)
    corrected_count_out = models.IntegerField(gettext_lazy("После корректировки: вышло"), null=True, blank=True)
    confidence = models.FloatField(gettext_lazy("Уверенность алгоритма"), null=True, blank=True)

    started_at = models.DateTimeField(gettext_lazy("Старт"), null=True, blank=True)
    finished_at = models.DateTimeField(gettext_lazy("Финиш"), null=True, blank=True)
    operator = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="counting_sessions",
        verbose_name=gettext_lazy("Оператор"),
    )
    reviewer = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviewed_counting_sessions",
        verbose_name=gettext_lazy("Проверил"),
    )

    model_version = models.ForeignKey(
        ModelVersion,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="counting_sessions",
        verbose_name=gettext_lazy("Версия модели"),
    )

    # --- Проверка оператором: алгоритм даёт предварительный результат, учётным
    # значением он становится только после явного решения человека. ---
    review_requested_at = models.DateTimeField(gettext_lazy("Передана на проверку"), null=True, blank=True)
    reviewed_at = models.DateTimeField(gettext_lazy("Проверена"), null=True, blank=True)
    review_outcome = models.CharField(
        gettext_lazy("Решение проверки"), max_length=30, choices=ReviewOutcome.choices, blank=True,
    )
    review_note = models.TextField(gettext_lazy("Комментарий проверяющего"), blank=True)

    # --- Происхождение результата: чем и с какими параметрами он получен. ---
    detector_kind = models.CharField(
        gettext_lazy("Детектор"), max_length=20, choices=DetectorKind.choices, blank=True,
    )
    pipeline_params = models.JSONField(
        gettext_lazy("Параметры подсчёта"),
        default=dict,
        blank=True,
        help_text=gettext_lazy("Пороги, классы, трекер, зона и версии ПО, с которыми получен результат."),
    )

    notes = models.TextField(gettext_lazy("Примечания"), blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = gettext_lazy("Сессия подсчёта")
        verbose_name_plural = gettext_lazy("Сессии подсчёта")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "status", "-created_at"], name="cs_tenant_status_idx"),
            models.Index(fields=["tenant", "camera"], name="cs_tenant_cam_idx"),
        ]

    def __str__(self):
        return gettext("Подсчёт: {species}, {time}").format(
            species=self.species.label, time=short_datetime(self.created_at))

    def clean(self):
        super().clean()
        for field_name in ("camera", "camera_session", "location", "target_group"):
            obj = getattr(self, field_name, None)
            if obj is None:
                continue
            if getattr(obj, "tenant_id", None) != self.tenant_id:
                raise ValidationError({field_name: gettext('{field_name} принадлежит другому хозяйству.').format(field_name=field_name)})

    @property
    def effective_count_in(self) -> int:
        """Рабочее значение: исправленное, если оно есть, иначе сырое. Не означает проверку."""
        return self.corrected_count_in if self.corrected_count_in is not None else self.raw_count_in

    @property
    def effective_count_out(self) -> int:
        """Рабочее значение «вышло»; см. effective_count_in."""
        return self.corrected_count_out if self.corrected_count_out is not None else self.raw_count_out

    @property
    def net_count(self) -> int:
        """Чистый прирост в загоне по рабочим значениям: вошло − вышло."""
        return self.effective_count_in - self.effective_count_out

    @property
    def is_confirmed(self) -> bool:
        """Результат стал учётным: человек явно подтвердил или исправил его."""
        return self.status == self.Status.COMPLETED and self.review_outcome in {
            self.ReviewOutcome.CONFIRMED_UNCHANGED, self.ReviewOutcome.CORRECTED,
        }

    @property
    def confirmed_count_in(self) -> int | None:
        """«Вошло» после проверки; None, пока результат не подтверждён."""
        return self.effective_count_in if self.is_confirmed else None

    @property
    def confirmed_count_out(self) -> int | None:
        """«Вышло» после проверки; None, пока результат не подтверждён."""
        return self.effective_count_out if self.is_confirmed else None

    @property
    def confirmed_net(self) -> int | None:
        """Чистый прирост после проверки; None, пока результат не подтверждён."""
        return self.net_count if self.is_confirmed else None

    @property
    def observed_count(self) -> int:
        """Сколько животных прошло по рабочим значениям: вышло для «из загона», иначе вошло − вышло."""
        if self.direction == self.Direction.OUT_OF_PEN:
            return self.effective_count_out
        return self.net_count

    @property
    def weak_candidate_share(self) -> float | None:
        """Доля рамок ниже рабочего порога среди всех кандидатов сессии (pipeline_params)."""
        share = ((self.pipeline_params or {}).get("candidates") or {}).get("weak_share")
        return float(share) if share is not None else None

    @property
    def weak_candidate_percent(self) -> int | None:
        """weak_candidate_share в процентах, округлённо (для страницы проверки)."""
        share = self.weak_candidate_share
        return round(share * 100) if share is not None else None

    @property
    def possible_undercount(self) -> bool:
        """
        Много слабых кандидатов: модель видит животных, но не уверена в них, и
        подсчёт может быть занижен. Только для обученной модели: у эвристики
        уверенность не откалибрована.
        """
        from django.conf import settings

        share = self.weak_candidate_share
        return (
            self.detector_kind == self.DetectorKind.MODEL
            and share is not None
            and share >= float(getattr(settings, "CV_UNDERCOUNT_WARN_SHARE", 0.15))
        )

    @property
    def no_candidates(self) -> bool:
        """
        Обученная модель не нашла за сессию ни одной рамки, даже слабой. Это не
        надёжный ноль: модель могла не увидеть животных вовсе (другая сцена,
        освещение), и доля слабых кандидатов тогда ничего не говорит.
        """
        cands = (self.pipeline_params or {}).get("candidates") or {}
        return (
            self.detector_kind == self.DetectorKind.MODEL
            and "counted" in cands
            and not cands.get("counted")
            and not cands.get("weak")
        )

    @property
    def expected_difference(self) -> int | None:
        """
        Перемещение части группы: подтверждённое число минус ожидаемое оператором.
        None, если это пересчёт группы, ожидаемое число не задано или результат не подтверждён.
        """
        if self.purpose != self.Purpose.MOVEMENT or self.expected_count is None or not self.is_confirmed:
            return None
        return self.observed_count - self.expected_count


# ---------------------------------------------------------------------------
# CountingEvent — событие пересечения линии/зоны (per track).
# ---------------------------------------------------------------------------
class CountingEvent(models.Model):
    """
    Иммутабельное событие: одно животное пересекло линию в определённом
    направлении. Накапливаются в течение CountingSession.
    """

    class Direction(models.TextChoices):
        IN = "in", gettext_lazy("Вошло")
        OUT = "out", gettext_lazy("Вышло")
        REJECTED = "rejected", gettext_lazy("Отклонено (низкая уверенность)")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="counting_events",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    session = models.ForeignKey(
        CountingSession,
        on_delete=models.PROTECT,
        related_name="events",
        verbose_name=gettext_lazy("Сессия"),
    )
    direction = models.CharField(gettext_lazy("Направление"), max_length=20, choices=Direction.choices)
    track_id = models.CharField(gettext_lazy("ID трека"), max_length=50, blank=True)
    confidence = models.FloatField(gettext_lazy("Уверенность"), default=0.0)
    bbox_json = models.JSONField("Bounding box", default=dict, blank=True)
    frame_capture = models.ForeignKey(
        "cameras.Capture",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="counting_events",
        verbose_name=gettext_lazy("Кадр"),
    )
    frame_index = models.PositiveIntegerField(
        gettext_lazy("Номер кадра"),
        null=True,
        blank=True,
        help_text=gettext_lazy("Номер кадра видео или съёмки, на котором засчитано пересечение."),
    )
    video_time_sec = models.FloatField(
        gettext_lazy("Время в видео, с"),
        null=True,
        blank=True,
        help_text=gettext_lazy("Момент пересечения от начала загруженного видео: по нему проверяющий находит событие."),
    )
    occurred_at = models.DateTimeField(gettext_lazy("Время события"), db_index=True)
    is_corrected_out = models.BooleanField(
        gettext_lazy("Исключено корректировкой"),
        default=False,
        help_text=gettext_lazy("Если отмечено — событие не учитывается в итоговом подсчёте."),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Событие подсчёта")
        verbose_name_plural = gettext_lazy("События подсчёта")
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
                immutable = ("direction", "track_id", "confidence", "occurred_at", "frame_index", "video_time_sec")
                original = CountingEvent.objects.filter(pk=self.pk).only(*immutable).first()
                if original is not None:
                    for f in immutable:
                        if getattr(original, f) != getattr(self, f):
                            raise ValueError(
                                gettext('Поле {f} события подсчёта изменять нельзя.').format(f=f),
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
        CONFIRMED = "confirmed", gettext_lazy("Подтверждено без изменений")
        FALSE_POSITIVE = "false_positive", gettext_lazy("Ложное срабатывание")
        MISSED = "missed", gettext_lazy("Пропуск (модель не заметила)")
        DOUBLE_COUNT = "double_count", gettext_lazy("Двойной учёт")
        OCCLUSION = "occlusion", gettext_lazy("Перекрытие")
        WRONG_DIRECTION = "wrong_direction", gettext_lazy("Неверное направление")
        OTHER = "other", gettext_lazy("Другое")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="counting_corrections",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    session = models.ForeignKey(
        CountingSession,
        on_delete=models.PROTECT,
        related_name="corrections",
        verbose_name=gettext_lazy("Сессия"),
    )
    target_event = models.ForeignKey(
        CountingEvent,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="corrections",
        verbose_name=gettext_lazy("Целевое событие"),
    )

    before_count_in = models.IntegerField(gettext_lazy("Было: вошло"))
    before_count_out = models.IntegerField(gettext_lazy("Было: вышло"))
    after_count_in = models.IntegerField(gettext_lazy("Стало: вошло"))
    after_count_out = models.IntegerField(gettext_lazy("Стало: вышло"))

    reason = models.CharField(gettext_lazy("Причина"), max_length=30, choices=Reason.choices)
    note = models.TextField(gettext_lazy("Комментарий"), blank=True)
    corrected_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="counting_corrections",
        verbose_name=gettext_lazy("Кто скорректировал"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Корректировка подсчёта")
        verbose_name_plural = gettext_lazy("Корректировки подсчёта")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_reason_display()} {short_datetime(self.created_at)}"

    def save(self, *args, **kwargs):
        # Иммутабельно: разрешён только INSERT (когда объект новый).
        if not self._state.adding:
            raise ValueError(gettext("Корректировку подсчёта изменять нельзя (журнал аудита)."))
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError(gettext("Удалять корректировки подсчёта запрещено (журнал аудита)."))


# ---------------------------------------------------------------------------
# HeadcountReconciliation — сверка подтверждённого подсчёта с реестром.
# ---------------------------------------------------------------------------
class HeadcountReconciliation(models.Model):
    """
    Сверка подтверждённого подсчёта камерой с поголовьем группы по учёту.

    Создаётся, когда проверяющий подтверждает или исправляет сессию с целевой
    группой. Хранит снимок реестра на момент решения (какие животные числились
    в группе), наблюдённое значение и расхождение. Реестр автоматически не
    меняется: расхождение разрешает человек — оформляет перемещение или
    выбытие обычными событиями учёта (они связываются со сверкой) либо
    признаёт ошибку подсчёта.

    Наблюдённое значение: «В загон» и «Двухсторонний счёт» — вошло − вышло,
    «Из загона» — вышло. Предполагается, что сессия охватывает прогон всей группы.
    """

    class Status(models.TextChoices):
        MATCHED = "matched", gettext_lazy("Совпало с учётом")
        OPEN = "open", gettext_lazy("Расхождение")
        RESOLVED = "resolved", gettext_lazy("Разобрано")

    class Resolution(models.TextChoices):
        REGISTRY_UPDATED = "registry_updated", gettext_lazy("Учёт исправлен событиями")
        COUNT_ERROR = "count_error", gettext_lazy("Ошибка подсчёта, учёт верен")
        ACCEPTED = "accepted", gettext_lazy("Принято без изменений учёта")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="headcount_reconciliations",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    session = models.OneToOneField(
        CountingSession,
        on_delete=models.PROTECT,
        related_name="reconciliation",
        verbose_name=gettext_lazy("Сессия подсчёта"),
    )
    target_group = models.ForeignKey(
        "core.HousingGroup",
        on_delete=models.PROTECT,
        related_name="headcount_reconciliations",
        verbose_name=gettext_lazy("Группа"),
    )
    expected_count = models.IntegerField(gettext_lazy("По учёту"))
    observed_count = models.IntegerField(gettext_lazy("По камере после проверки"))
    discrepancy = models.IntegerField(gettext_lazy("Расхождение"), help_text=gettext_lazy("По камере − по учёту."))
    registry_snapshot = models.JSONField(
        gettext_lazy("Снимок учёта"),
        default=list,
        blank=True,
        help_text=gettext_lazy("Животные, числившиеся в группе в момент съёмки: id и инвентарный номер."),
    )
    snapshot_at = models.DateTimeField(
        gettext_lazy("Время снимка"),
        help_text=gettext_lazy("Момент съёмки, на который взято поголовье по учёту."),
    )
    changed_since_recording = models.PositiveIntegerField(
        gettext_lazy("Изменилось после съёмки"),
        default=0,
        help_text=gettext_lazy(
            "Сколько животных вошло в группу или вышло из неё по учёту между съёмкой и решением проверяющего."
        ),
    )
    status = models.CharField(gettext_lazy("Статус"), max_length=20, choices=Status.choices)
    resolution = models.CharField(
        gettext_lazy("Как разобрано"), max_length=30, choices=Resolution.choices, blank=True,
    )
    resolution_note = models.TextField(gettext_lazy("Комментарий"), blank=True)
    resolved_by = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="resolved_headcount_reconciliations",
        verbose_name=gettext_lazy("Кто разобрал"),
    )
    resolved_at = models.DateTimeField(gettext_lazy("Когда разобрано"), null=True, blank=True)
    transfer_events = models.ManyToManyField(
        "events.TransferRecord",
        blank=True,
        related_name="headcount_reconciliations",
        verbose_name=gettext_lazy("Перемещения, исправившие учёт"),
    )
    culling_events = models.ManyToManyField(
        "events.CullingDecision",
        blank=True,
        related_name="headcount_reconciliations",
        verbose_name=gettext_lazy("Выбытия, исправившие учёт"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = gettext_lazy("Сверка поголовья")
        verbose_name_plural = gettext_lazy("Сверки поголовья")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "status", "-created_at"], name="hr_tenant_status_idx"),
            models.Index(fields=["target_group", "-created_at"], name="hr_group_time_idx"),
        ]

    def __str__(self):
        return gettext("Сверка {group}: {observed} / {expected}").format(
            group=self.target_group, observed=self.observed_count, expected=self.expected_count)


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
        MODEL = "model", gettext_lazy("Модель")
        BASELINE_HEURISTIC = "baseline_heuristic", gettext_lazy("Эвристика (без обучения)")
        MANUAL = "manual", gettext_lazy("Ручная оценка")
        MANUAL_OVERRIDE = "manual_override", gettext_lazy("Ручная корректировка")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="health_assessments",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    species = models.ForeignKey(
        "core.Species",
        on_delete=models.PROTECT,
        related_name="health_assessments",
        verbose_name=gettext_lazy("Вид"),
    )
    animal = models.ForeignKey(
        "core.Animal",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="health_assessments",
        verbose_name=gettext_lazy("Животное"),
    )
    unknown_animal_ref = models.CharField(
        gettext_lazy("Ссылка на неизвестное животное"),
        max_length=100,
        blank=True,
        help_text=gettext_lazy("Если animal=NULL, идентификатор (track_id, серийник снимка) для связи."),
    )

    source_capture = models.ForeignKey(
        "cameras.Capture",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="health_assessments",
        verbose_name=gettext_lazy("Исходный снимок"),
    )
    source_point_cloud = models.ForeignKey(
        "cameras.PointCloud",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="health_assessments",
        verbose_name=gettext_lazy("Исходное облако точек"),
    )
    session = models.ForeignKey(
        "cameras.CameraSession",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="health_assessments",
        verbose_name=gettext_lazy("Сессия"),
    )
    inference_run = models.ForeignKey(
        InferenceRun,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="health_assessments",
        verbose_name=gettext_lazy("Запуск инференса"),
    )

    score = models.PositiveSmallIntegerField(
        gettext_lazy("Оценка (1-5)"),
        help_text=gettext_lazy("1 — крайне худое, 5 — ожирение. Видо-специфично."),
    )
    confidence = models.FloatField(gettext_lazy("Уверенность (0..1)"), null=True, blank=True)
    explanation = models.TextField(
        gettext_lazy("Объяснение"),
        help_text=gettext_lazy("Человекочитаемое обоснование оценки на русском языке."),
    )
    evidence_json = models.JSONField(
        gettext_lazy("Признаки"),
        default=dict,
        blank=True,
        help_text=gettext_lazy("Структурированные признаки: visible_ribs, hip_bones, coat_condition, posture, etc."),
    )

    source = models.CharField(gettext_lazy("Источник"), max_length=30, choices=Source.choices, default=Source.MODEL)
    model_version = models.ForeignKey(
        ModelVersion,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="health_assessments",
        verbose_name=gettext_lazy("Версия модели"),
    )

    manual_override = models.BooleanField(gettext_lazy("Ручная корректировка"), default=False)
    parent_assessment = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="overrides",
        verbose_name=gettext_lazy("Корректирует"),
    )

    reviewer = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="health_assessments_reviewed",
        verbose_name=gettext_lazy("Эксперт"),
    )
    reviewer_comment = models.TextField(gettext_lazy("Комментарий эксперта"), blank=True)
    assessed_at = models.DateTimeField(gettext_lazy("Время оценки"), db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    is_effective = models.BooleanField(
        gettext_lazy("Актуальная"),
        default=True,
        db_index=True,
        help_text=gettext_lazy("Снимается, если оценку заменили ручной корректировкой (создаётся новая оценка)."),
    )

    history = HistoricalRecords()

    class Meta:
        verbose_name = gettext_lazy("Оценка состояния")
        verbose_name_plural = gettext_lazy("Оценки состояния")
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
        target = self.animal or self.unknown_animal_ref or "—"
        return gettext("BCS {score}: {target} ({species})").format(
            score=self.score, target=target, species=self.species.label)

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
                                gettext('Поле {f} оценки состояния изменять нельзя. Создайте новую оценку с ручной корректировкой.').format(f=f),
                            )
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if not 1 <= self.score <= 5:
            raise ValidationError({"score": gettext("Оценка должна быть от 1 до 5.")})
        if not self.animal and not self.unknown_animal_ref:
            raise ValidationError(
                gettext("Должно быть указано животное или unknown_animal_ref."),
            )
        if self.confidence is not None and not 0.0 <= self.confidence <= 1.0:
            raise ValidationError({"confidence": gettext("Уверенность должна быть в диапазоне [0..1].")})
        for field_name in ("animal", "source_capture", "source_point_cloud", "session"):
            obj = getattr(self, field_name, None)
            if obj is None:
                continue
            if getattr(obj, "tenant_id", None) != self.tenant_id:
                raise ValidationError({field_name: gettext('{field_name} принадлежит другому хозяйству.').format(field_name=field_name)})

    def delete(self, *args, **kwargs):
        raise ValueError(gettext("Удалять оценки состояния запрещено."))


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
        PENDING = "pending", gettext_lazy("Ожидает обработки")
        EXTRACTING = "extracting", gettext_lazy("Извлекаются кадры")
        INFERRING = "inferring", gettext_lazy("Идёт инференс")
        COMPLETED = "completed", gettext_lazy("Завершено")
        FAILED = "failed", gettext_lazy("Ошибка")
        CANCELLED = "cancelled", gettext_lazy("Отменено")

    class Mode(models.TextChoices):
        FAST = "fast", gettext_lazy("Быстрый (каждый N-й кадр)")
        ACCURATE = "accurate", gettext_lazy("Точный (каждый кадр)")
        FRAME_BY_FRAME = "frame_by_frame", gettext_lazy("Покадровый (с превью)")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="uploaded_videos",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    uploaded_by = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="uploaded_videos",
        verbose_name=gettext_lazy("Загрузил"),
    )

    file = models.FileField(
        gettext_lazy("Файл видео"),
        upload_to=_uploaded_video_path,
        max_length=512,
    )
    original_name = models.CharField(gettext_lazy("Оригинальное имя"), max_length=255, blank=True)
    size_bytes = models.BigIntegerField(gettext_lazy("Размер (байт)"), default=0)
    sha256 = models.CharField("SHA-256", max_length=64, blank=True, db_index=True)
    mime_type = models.CharField("MIME", max_length=100, blank=True)
    duration_sec = models.FloatField(gettext_lazy("Длительность (сек)"), null=True, blank=True)
    fps = models.FloatField(gettext_lazy("FPS оригинала"), null=True, blank=True)
    width = models.IntegerField(gettext_lazy("Ширина"), null=True, blank=True)
    height = models.IntegerField(gettext_lazy("Высота"), null=True, blank=True)

    species = models.ForeignKey(
        "core.Species",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="uploaded_videos",
        verbose_name=gettext_lazy("Вид"),
    )
    model_version = models.ForeignKey(
        ModelVersion,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="uploaded_videos",
        verbose_name=gettext_lazy("Модель"),
    )
    target_group = models.ForeignKey(
        "core.HousingGroup",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="uploaded_videos",
        verbose_name=gettext_lazy("Целевая группа"),
        help_text=gettext_lazy("С поголовьем этой группы сверяется подтверждённый подсчёт."),
    )
    purpose = models.CharField(
        gettext_lazy("Цель подсчёта"),
        max_length=20,
        choices=CountingSession.Purpose.choices,
        default=CountingSession.Purpose.FULL_RECOUNT,
    )
    expected_count = models.PositiveIntegerField(gettext_lazy("Ожидаемое число"), null=True, blank=True)
    recorded_at = models.DateTimeField(
        gettext_lazy("Время съёмки"),
        null=True,
        blank=True,
        help_text=gettext_lazy("Когда снято видео; если не указано — время загрузки."),
    )
    mode = models.CharField(gettext_lazy("Режим"), max_length=20, choices=Mode.choices, default=Mode.FAST)
    frame_skip = models.PositiveSmallIntegerField(
        gettext_lazy("Шаг между кадрами"),
        default=3,
        help_text=gettext_lazy("1 = обрабатывать каждый кадр; 3 = каждый третий и т.д."),
    )
    zone_config = models.JSONField(
        gettext_lazy("Конфигурация зоны"),
        default=dict,
        blank=True,
        help_text='{"line": [[x1,y1],[x2,y2]]} | {"polygon": [...]} | {"gate": {...}}',
    )
    direction = models.CharField(
        gettext_lazy("Направление"),
        max_length=20,
        choices=CountingSession.Direction.choices,
        default=CountingSession.Direction.INTO_PEN,
    )

    status = models.CharField(gettext_lazy("Статус"), max_length=20, choices=Status.choices, default=Status.PENDING)
    progress_pct = models.PositiveSmallIntegerField(gettext_lazy("Прогресс, %"), default=0)
    started_at = models.DateTimeField(gettext_lazy("Старт"), null=True, blank=True)
    finished_at = models.DateTimeField(gettext_lazy("Финиш"), null=True, blank=True)
    error_message = models.TextField(gettext_lazy("Сообщение об ошибке"), blank=True)

    counting_session = models.OneToOneField(
        CountingSession,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="uploaded_video",
        verbose_name=gettext_lazy("Связанная сессия подсчёта"),
    )
    result_json = models.JSONField(
        gettext_lazy("Результат"),
        default=dict,
        blank=True,
        help_text=gettext_lazy("Сводная статистика: count_in, count_out, frames_processed, fps_processed, avg_confidence."),
    )
    overlay_video_path = models.CharField(
        gettext_lazy("Видео с разметкой"),
        max_length=1024,
        blank=True,
        help_text=gettext_lazy("Относительно MEDIA_ROOT. Пусто, если видео с разметкой не запрашивалось."),
    )
    report_pdf_path = models.CharField(gettext_lazy("Отчёт PDF"), max_length=1024, blank=True)
    report_csv_path = models.CharField(gettext_lazy("Отчёт CSV"), max_length=1024, blank=True)

    celery_task_id = models.CharField("Celery task ID", max_length=64, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = gettext_lazy("Загруженное видео")
        verbose_name_plural = gettext_lazy("Загруженные видео")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "status", "-created_at"], name="uv_tenant_status_idx"),
            models.Index(fields=["tenant", "-created_at"], name="uv_tenant_time_idx"),
        ]

    def __str__(self):
        return gettext("Видео {name} [{status}]").format(
            name=self.original_name or self.id, status=self.get_status_display())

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
        LOW_CONFIDENCE = "low_confidence", gettext_lazy("Низкая уверенность")
        ALL_LOW_CONFIDENCE = "all_low_confidence", gettext_lazy("Все детекции отброшены порогом")
        ID_SWITCH = "id_switch", gettext_lazy("Подозрение на переключение трека")
        BBOX_OVERLAP = "bbox_overlap", gettext_lazy("Сильное перекрытие рамок")
        OPERATOR_MARK = "operator_mark", gettext_lazy("Отмечено оператором вручную")
        EMPTY_DETECTION = "empty_detection", gettext_lazy("Пустой кадр (детекций нет)")
        OTHER = "other", gettext_lazy("Другое")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="difficult_frames",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    uploaded_video = models.ForeignKey(
        "UploadedVideo",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="difficult_frames",
        verbose_name=gettext_lazy("Видео"),
    )
    counting_session = models.ForeignKey(
        CountingSession,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="difficult_frames",
        verbose_name=gettext_lazy("Сессия подсчёта"),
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
        verbose_name=gettext_lazy("Модель, давшая результат"),
    )

    frame_index = models.IntegerField(gettext_lazy("Индекс кадра"), default=0)
    timestamp_sec = models.FloatField(gettext_lazy("Секунда в видео"), null=True, blank=True)
    reason = models.CharField(gettext_lazy("Причина"), max_length=30, choices=Reason.choices)
    confidence = models.FloatField(gettext_lazy("Макс. уверенность"), null=True, blank=True)
    detections_json = models.JSONField(
        gettext_lazy("Детекции"),
        default=list,
        blank=True,
        help_text="[{bbox, score, class_id, class_name}, ...]",
    )
    notes = models.TextField(gettext_lazy("Заметки"), blank=True)

    preview_image = models.ImageField(
        gettext_lazy("Превью"),
        upload_to=_difficult_frame_path,
        null=True,
        blank=True,
        max_length=512,
        help_text=gettext_lazy("JPEG/PNG исходного кадра, при необходимости с разметкой."),
    )

    is_reviewed = models.BooleanField(gettext_lazy("Проверено"), default=False)
    reviewed_by = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviewed_difficult_frames",
        verbose_name=gettext_lazy("Проверил"),
    )
    reviewed_at = models.DateTimeField(gettext_lazy("Время проверки"), null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Спорный кадр")
        verbose_name_plural = gettext_lazy("Спорные кадры")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "is_reviewed", "-created_at"], name="df_tenant_reviewed_idx"),
            models.Index(fields=["tenant", "reason"], name="df_tenant_reason_idx"),
        ]

    def __str__(self):
        return gettext("Спорный кадр {frame} [{reason}]").format(
            frame=self.frame_index, reason=self.get_reason_display())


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
        verbose_name=gettext_lazy("Оценка"),
    )
    feature_code = models.CharField(
        gettext_lazy("Код признака"),
        max_length=50,
        help_text=gettext_lazy('Напр. "visible_ribs", "hip_bones", "coat_condition", "spine_visibility".'),
    )
    feature_label = models.CharField(gettext_lazy("Признак (рус.)"), max_length=200)
    value_text = models.CharField(gettext_lazy("Значение"), max_length=200, blank=True)
    value_numeric = models.FloatField(gettext_lazy("Число"), null=True, blank=True)
    weight = models.FloatField(gettext_lazy("Вклад в оценку"), null=True, blank=True)

    class Meta:
        verbose_name = gettext_lazy("Признак оценки")
        verbose_name_plural = gettext_lazy("Признаки оценки")
        ordering = ["assessment", "feature_code"]

    def __str__(self):
        return f"{self.feature_label}: {self.value_text or self.value_numeric}"
