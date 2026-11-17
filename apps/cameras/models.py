"""
Модели для учёта камер, сессий съёмки, RGB/depth-снимков и облаков точек.

Принципы:
    1. Tenant isolation — все объекты привязаны к accounts.Tenant.
    2. Иммутабельность данных съёмки: Capture/PointCloud нельзя редактировать
       после создания (только soft-delete через is_archived).
    3. checksum (sha256) для дедупликации и проверки целостности.
    4. metadata_json — расширяемое хранилище техн. метаданных (intrinsics,
       extrinsics, ISO/exposure, model_version, и т.д.).
    5. file_path — относительный путь от MEDIA_ROOT/S3_BUCKET, без раскрытия
       абсолютных путей наружу (защита от path traversal).
"""
from __future__ import annotations

import uuid

from django.core.exceptions import ValidationError
from django.db import models
from django.utils.translation import gettext, gettext_lazy
from simple_history.models import HistoricalRecords

from apps.core.i18n import short_datetime


# ---------------------------------------------------------------------------
# CameraDevice — физическая камера, известная системе.
# ---------------------------------------------------------------------------
class CameraDevice(models.Model):
    """
    Камера, зарегистрированная в системе. Может быть подключена к
    локальному camera-agent или сетевая (RTSP/ONVIF).

    `serial_number` уникален в рамках tenant — два разных хозяйства могут
    использовать одинаковые серийники без конфликта.
    """

    class Kind(models.TextChoices):
        ZED_2I = "zed_2i", "ZED 2i (Stereolabs)"
        REALSENSE_D435 = "realsense_d435", "Intel RealSense D435"
        REALSENSE_D435I = "realsense_d435i", "Intel RealSense D435i"
        REALSENSE_D455 = "realsense_d455", "Intel RealSense D455"
        WEBCAM = "webcam", gettext_lazy("USB-камера (UVC)")
        RTSP = "rtsp", gettext_lazy("IP-камера (RTSP)")
        # Видеофайл «как камера» — для демонстрации без железа. Кадры
        # читаются по кругу из локального mp4/avi/mov.
        VIDEO_FILE = "video_file", gettext_lazy("Локальный видеофайл (демо-источник)")
        MOCK = "mock", gettext_lazy("Симулятор (только для тестов/CI)")

    class Status(models.TextChoices):
        UNKNOWN = "unknown", gettext_lazy("Неизвестно")
        ONLINE = "online", gettext_lazy("Подключена")
        OFFLINE = "offline", gettext_lazy("Отключена")
        ERROR = "error", gettext_lazy("Ошибка")
        BUSY = "busy", gettext_lazy("Занята операцией")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="cameras",
        verbose_name=gettext_lazy("Хозяйство"),
    )

    name = models.CharField(gettext_lazy("Название"), max_length=200)
    kind = models.CharField(gettext_lazy("Тип"), max_length=30, choices=Kind.choices)
    serial_number = models.CharField(
        gettext_lazy("Серийный номер"),
        max_length=100,
        blank=True,
        help_text=gettext_lazy("Серийный номер из SDK; для имитации камеры — любой."),
    )
    agent_id = models.CharField(
        gettext_lazy("Идентификатор агента камер"),
        max_length=100,
        blank=True,
        help_text=(
            gettext_lazy("Идентификатор локального агента камер, к которому подключена камера. "
            "У веб-сервера нет прямого доступа к USB — команды идут через агента.")
        ),
    )
    location = models.ForeignKey(
        "core.Location",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cameras",
        verbose_name=gettext_lazy("Локация"),
    )
    species = models.ForeignKey(
        "core.Species",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cameras",
        verbose_name=gettext_lazy("Целевой вид (опционально)"),
    )

    # SDK / capabilities
    supports_rgb = models.BooleanField("RGB", default=True)
    supports_depth = models.BooleanField("Depth", default=False)
    supports_point_cloud = models.BooleanField(gettext_lazy("Облако точек"), default=False)
    supports_imu = models.BooleanField("IMU", default=False)
    sdk_version = models.CharField(gettext_lazy("Версия SDK"), max_length=50, blank=True)

    # Опциональные параметры по умолчанию (могут быть переопределены в сессии)
    default_resolution = models.CharField(
        gettext_lazy("Разрешение по умолчанию"),
        max_length=30,
        blank=True,
        help_text=gettext_lazy('Напр. "1920x1080" или "HD720".'),
    )
    default_fps = models.PositiveSmallIntegerField(gettext_lazy("FPS по умолчанию"), null=True, blank=True)

    # Состояние (обновляется агентом через heartbeat)
    status = models.CharField(
        gettext_lazy("Статус"),
        max_length=20,
        choices=Status.choices,
        default=Status.UNKNOWN,
    )
    last_heartbeat_at = models.DateTimeField(gettext_lazy("Последний сигнал"), null=True, blank=True)
    last_error = models.TextField(gettext_lazy("Последняя ошибка"), blank=True)

    # Конфигурация (intrinsics/extrinsics, кастомные параметры SDK)
    config_json = models.JSONField(gettext_lazy("Конфигурация"), default=dict, blank=True)

    is_active = models.BooleanField(gettext_lazy("Активна"), default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = gettext_lazy("Камера")
        verbose_name_plural = gettext_lazy("Камеры")
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "serial_number"],
                name="camera_unique_tenant_serial",
                condition=models.Q(serial_number__gt=""),
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "status"], name="camera_tenant_status_idx"),
            models.Index(fields=["tenant", "kind"], name="camera_tenant_kind_idx"),
        ]

    def __str__(self):
        return f"{self.name} ({self.get_kind_display()})"


# ---------------------------------------------------------------------------
# CameraSession — серия снимков, привязанная к камере и (опционально) животному.
# ---------------------------------------------------------------------------
class CameraSession(models.Model):
    """
    Сессия съёмки. Объединяет последовательность снимков (Capture) и/или
    облаков точек одной целевой темы (одно животное, или проход через ворота,
    или тестовая калибровка). Имеет жизненный цикл running → completed/cancelled.

    Папка хранения формируется по шаблону:
        data/captures/{species_code or 'unknown'}/{animal_id or 'unknown'}/{session_id}/
    """

    class Mode(models.TextChoices):
        MANUAL = "manual", gettext_lazy("Ручная съёмка")
        AUTO = "auto", gettext_lazy("Автоматическая")
        SCHEDULED = "scheduled", gettext_lazy("По расписанию")
        COUNTING = "counting", gettext_lazy("Проход животных (подсчёт)")
        HEALTH = "health", gettext_lazy("Оценка состояния")

    class Status(models.TextChoices):
        DRAFT = "draft", gettext_lazy("Черновик")
        RUNNING = "running", gettext_lazy("Идёт съёмка")
        COMPLETED = "completed", gettext_lazy("Завершена")
        CANCELLED = "cancelled", gettext_lazy("Отменена")
        FAILED = "failed", gettext_lazy("Ошибка")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="camera_sessions",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    camera = models.ForeignKey(
        CameraDevice,
        on_delete=models.PROTECT,
        related_name="sessions",
        verbose_name=gettext_lazy("Камера"),
    )
    name = models.CharField(gettext_lazy("Название сессии"), max_length=200, blank=True)
    mode = models.CharField(gettext_lazy("Режим"), max_length=20, choices=Mode.choices, default=Mode.MANUAL)
    status = models.CharField(gettext_lazy("Статус"), max_length=20, choices=Status.choices, default=Status.DRAFT)

    species = models.ForeignKey(
        "core.Species",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="camera_sessions",
        verbose_name=gettext_lazy("Вид"),
    )
    animal = models.ForeignKey(
        "core.Animal",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="camera_sessions",
        verbose_name=gettext_lazy("Животное (если известно)"),
    )
    location = models.ForeignKey(
        "core.Location",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="camera_sessions",
        verbose_name=gettext_lazy("Локация"),
    )
    operator = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="camera_sessions",
        verbose_name=gettext_lazy("Оператор"),
    )

    comment = models.TextField(gettext_lazy("Комментарий"), blank=True)
    params_json = models.JSONField(
        gettext_lazy("Параметры съёмки"),
        default=dict,
        blank=True,
        help_text=gettext_lazy("Resolution, fps, exposure, gain, depth_mode, и т.д."),
    )

    started_at = models.DateTimeField(gettext_lazy("Начало"), null=True, blank=True)
    finished_at = models.DateTimeField(gettext_lazy("Окончание"), null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    storage_prefix = models.CharField(
        gettext_lazy("Префикс хранилища"),
        max_length=512,
        blank=True,
        help_text=gettext_lazy("Относительный путь от MEDIA_ROOT/S3_BUCKET. Заполняется автоматически."),
    )

    is_archived = models.BooleanField(gettext_lazy("Архивирована"), default=False)

    history = HistoricalRecords()

    class Meta:
        verbose_name = gettext_lazy("Сессия съёмки")
        verbose_name_plural = gettext_lazy("Сессии съёмки")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "status", "-created_at"], name="cam_sess_tenant_status_idx"),
            models.Index(fields=["tenant", "camera"], name="cam_sess_tenant_camera_idx"),
            models.Index(fields=["tenant", "animal"], name="cam_sess_tenant_animal_idx"),
        ]

    def __str__(self):
        label = self.name or f"session-{self.id}"
        return f"{label} [{self.get_status_display()}]"

    def save(self, *args, **kwargs):
        if not self.storage_prefix:
            species_code = self.species.code if self.species_id else "unknown"
            animal_part = str(self.animal_id) if self.animal_id else "unknown"
            self.storage_prefix = f"captures/{species_code}/{animal_part}/{self.id}"
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        # tenant isolation: камера/животное/локация должны принадлежать тому же tenant.
        for field_name in ("camera", "animal", "location", "species"):
            obj = getattr(self, field_name, None)
            if obj is None:
                continue
            obj_tenant_id = getattr(obj, "tenant_id", None)
            if obj_tenant_id is None:  # Species не имеет tenant
                continue
            if obj_tenant_id != self.tenant_id:
                raise ValidationError(
                    {field_name: gettext('{field_name} принадлежит другому хозяйству.').format(field_name=field_name)},
                )


# ---------------------------------------------------------------------------
# Capture — снимок (RGB, depth, point-map, маска и т.д.).
# ---------------------------------------------------------------------------
class Capture(models.Model):
    """
    Один снимок. Может быть RGB-фото, depth-картой, визуализацией глубины,
    маской, и т.д. Сырое облако точек хранится в PointCloud (отдельная модель,
    т.к. бинарный формат и обычно крупнее).

    Поле `source_capture` указывает на родительский снимок для производных
    кадров (например, point_map → depth, mask → rgb).
    """

    class Kind(models.TextChoices):
        RGB = "rgb", gettext_lazy("RGB-фото")
        DEPTH = "depth", gettext_lazy("Карта глубины")
        POINT_MAP = "point_map", gettext_lazy("Карта точек (визуализация)")
        IR = "ir", gettext_lazy("ИК-кадр")
        MASK = "mask", gettext_lazy("Маска сегментации")
        PREVIEW = "preview", gettext_lazy("Превью")
        DETECTION_OVERLAY = "detection_overlay", gettext_lazy("Кадр с детекциями")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="captures",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    session = models.ForeignKey(
        CameraSession,
        on_delete=models.PROTECT,
        related_name="captures",
        verbose_name=gettext_lazy("Сессия"),
    )
    camera = models.ForeignKey(
        CameraDevice,
        on_delete=models.PROTECT,
        related_name="captures",
        verbose_name=gettext_lazy("Камера"),
    )
    animal = models.ForeignKey(
        "core.Animal",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="captures",
        verbose_name=gettext_lazy("Животное"),
    )

    kind = models.CharField(gettext_lazy("Тип"), max_length=30, choices=Kind.choices)
    file_path = models.CharField(
        gettext_lazy("Путь к файлу"),
        max_length=1024,
        help_text=gettext_lazy("Относительно MEDIA_ROOT/S3_BUCKET. Абсолютные пути запрещены."),
    )
    mime_type = models.CharField(gettext_lazy("MIME-тип"), max_length=100, blank=True)
    file_format = models.CharField(gettext_lazy("Формат"), max_length=20, blank=True)
    size_bytes = models.PositiveBigIntegerField(gettext_lazy("Размер (байт)"), null=True, blank=True)
    checksum_sha256 = models.CharField("SHA-256", max_length=64, blank=True)
    width = models.PositiveIntegerField(gettext_lazy("Ширина"), null=True, blank=True)
    height = models.PositiveIntegerField(gettext_lazy("Высота"), null=True, blank=True)

    captured_at = models.DateTimeField(gettext_lazy("Время съёмки"), db_index=True)
    frame_index = models.PositiveIntegerField(
        gettext_lazy("Номер кадра в сессии"),
        null=True,
        blank=True,
        help_text=gettext_lazy("Для серий и видеозаписей."),
    )

    source_capture = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="derived_captures",
        verbose_name=gettext_lazy("Исходный снимок"),
        help_text=gettext_lazy("Для производных кадров (визуализация глубины и т. п.)."),
    )

    metadata_json = models.JSONField(
        gettext_lazy("Метаданные"),
        default=dict,
        blank=True,
        help_text="Intrinsics, extrinsics, exposure, gain, distance_units, model_version, mock_flag.",
    )

    is_mock = models.BooleanField(
        gettext_lazy("Создано имитацией камеры"),
        default=False,
        help_text=gettext_lazy("Если отмечено — результат нельзя использовать для рабочих выводов."),
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Снимок")
        verbose_name_plural = gettext_lazy("Снимки")
        ordering = ["-captured_at"]
        indexes = [
            models.Index(fields=["tenant", "session", "kind"], name="capture_sess_kind_idx"),
            models.Index(fields=["tenant", "animal", "-captured_at"], name="capture_animal_idx"),
            models.Index(fields=["tenant", "kind", "-captured_at"], name="capture_kind_idx"),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} {short_datetime(self.captured_at)}"

    def save(self, *args, **kwargs):
        # Снимки иммутабельны: после создания нельзя менять file_path/kind/checksum.
        if not self._state.adding:
            allowed = kwargs.pop("_allow_update", False)
            if not allowed:
                original = Capture.objects.filter(pk=self.pk).first()
                if original is not None:
                    immutable_fields = ("file_path", "kind", "checksum_sha256", "session_id", "camera_id")
                    for f in immutable_fields:
                        if getattr(original, f) != getattr(self, f):
                            raise ValueError(
                                gettext('Поле {f} у существующего снимка изменять нельзя.').format(f=f),
                            )
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.session_id and self.session.tenant_id != self.tenant_id:
            raise ValidationError({"session": gettext("Сессия принадлежит другому хозяйству.")})
        if self.camera_id and self.camera.tenant_id != self.tenant_id:
            raise ValidationError({"camera": gettext("Камера принадлежит другому хозяйству.")})
        if self.animal_id and self.animal.tenant_id != self.tenant_id:
            raise ValidationError({"animal": gettext("Животное принадлежит другому хозяйству.")})
        # Защита от path traversal.
        if self.file_path:
            normalized = self.file_path.replace("\\", "/")
            if normalized.startswith("/") or ".." in normalized.split("/"):
                raise ValidationError({"file_path": gettext("Недопустимый путь (path traversal).")})

    def delete(self, *args, **kwargs):
        raise ValueError(gettext("Удалять снимки запрещено. Архивируйте сессию."))


# ---------------------------------------------------------------------------
# PointCloud — облако точек (raw или reconstructed).
# ---------------------------------------------------------------------------
class PointCloud(models.Model):
    """
    Облако точек (3D). Хранится в PLY/PCD/NPY. Связано с сессией и (опционально)
    с RGB/depth-снимками, из которых построено.
    """

    class Kind(models.TextChoices):
        RAW = "raw", gettext_lazy("Сырое")
        RECONSTRUCTED = "reconstructed", gettext_lazy("Восстановленное")
        DOWNSAMPLED = "downsampled", gettext_lazy("Прореженное")
        FILTERED = "filtered", gettext_lazy("Отфильтрованное")
        MESHED = "meshed", gettext_lazy("Меш")

    class Format(models.TextChoices):
        PLY = "ply", "PLY"
        PCD = "pcd", "PCD"
        NPY = "npy", "NumPy .npy"
        XYZ = "xyz", "XYZ ASCII"
        OBJ = "obj", "OBJ (mesh)"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="point_clouds",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    session = models.ForeignKey(
        CameraSession,
        on_delete=models.PROTECT,
        related_name="point_clouds",
        verbose_name=gettext_lazy("Сессия"),
    )
    camera = models.ForeignKey(
        CameraDevice,
        on_delete=models.PROTECT,
        related_name="point_clouds",
        verbose_name=gettext_lazy("Камера"),
    )
    animal = models.ForeignKey(
        "core.Animal",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="point_clouds",
        verbose_name=gettext_lazy("Животное"),
    )

    kind = models.CharField(gettext_lazy("Тип"), max_length=20, choices=Kind.choices, default=Kind.RAW)
    file_format = models.CharField(gettext_lazy("Формат"), max_length=10, choices=Format.choices, default=Format.PLY)
    file_path = models.CharField(gettext_lazy("Путь к файлу"), max_length=1024)
    size_bytes = models.PositiveBigIntegerField(gettext_lazy("Размер (байт)"), null=True, blank=True)
    checksum_sha256 = models.CharField("SHA-256", max_length=64, blank=True)
    num_points = models.PositiveBigIntegerField(gettext_lazy("Количество точек"), null=True, blank=True)

    source_rgb = models.ForeignKey(
        Capture,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="point_clouds_from_rgb",
        verbose_name=gettext_lazy("Исходный RGB"),
    )
    source_depth = models.ForeignKey(
        Capture,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="point_clouds_from_depth",
        verbose_name=gettext_lazy("Исходная глубина"),
    )
    parent_cloud = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="derived_clouds",
        verbose_name=gettext_lazy("Исходное облако"),
        help_text=gettext_lazy("Для восстановленного или прореженного облака — ссылка на исходное."),
    )

    captured_at = models.DateTimeField(gettext_lazy("Время съёмки"), db_index=True)

    metadata_json = models.JSONField(
        gettext_lazy("Метаданные"),
        default=dict,
        blank=True,
        help_text=gettext_lazy("Intrinsics, extrinsics, voxel_size, выполненные шаги обработки."),
    )

    model_version = models.ForeignKey(
        "cv.ModelVersion",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="point_clouds",
        verbose_name=gettext_lazy("Версия модели (для восстановленного облака)"),
    )

    is_mock = models.BooleanField("Mock", default=False)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Облако точек")
        verbose_name_plural = gettext_lazy("Облака точек")
        ordering = ["-captured_at"]
        indexes = [
            models.Index(fields=["tenant", "session", "kind"], name="pc_sess_kind_idx"),
            models.Index(fields=["tenant", "animal", "-captured_at"], name="pc_animal_idx"),
        ]

    def __str__(self):
        return gettext("Облако точек ({kind}) {id}").format(kind=self.get_kind_display(), id=self.id)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            allowed = kwargs.pop("_allow_update", False)
            if not allowed:
                original = PointCloud.objects.filter(pk=self.pk).first()
                if original is not None:
                    for f in ("file_path", "kind", "checksum_sha256", "session_id", "camera_id"):
                        if getattr(original, f) != getattr(self, f):
                            raise ValueError(
                                gettext('Поле {f} у существующего облака точек изменять нельзя.').format(f=f),
                            )
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        for field_name in ("session", "camera", "animal"):
            obj = getattr(self, field_name, None)
            if obj is None:
                continue
            if getattr(obj, "tenant_id", None) != self.tenant_id:
                raise ValidationError({field_name: gettext('{field_name} принадлежит другому хозяйству.').format(field_name=field_name)})
        if self.file_path:
            normalized = self.file_path.replace("\\", "/")
            if normalized.startswith("/") or ".." in normalized.split("/"):
                raise ValidationError({"file_path": gettext("Недопустимый путь (path traversal).")})

    def delete(self, *args, **kwargs):
        raise ValueError(gettext("Удалять облака точек запрещено."))


# ---------------------------------------------------------------------------
# MultiCameraSession — одновременная запись с нескольких камер.
# ---------------------------------------------------------------------------
class MultiCameraSession(models.Model):
    """
    Координированная сессия записи с нескольких камер одновременно.

    Когда оператор выбирает в UI несколько камер и нажимает «Начать запись»,
    создаётся одна MultiCameraSession + N MultiCameraSessionDevice (по одной
    на камеру). Каждая device-запись затем привязывается к своему
    RecordingSession.

    Hardware sync поддерживается ТОЛЬКО если конкретные камеры физически
    поддерживают синхронизацию по trigger-пину. По умолчанию используется
    software sync: timestamp каждого кадра логируется относительно начала
    multi-сессии, в manifest пишутся per-device offsets.
    """

    class Mode(models.TextChoices):
        MANUAL = "manual", gettext_lazy("Ручная запись")
        COUNTING = "counting", gettext_lazy("Подсчёт прохода")
        HEALTH = "health", gettext_lazy("Оценка состояния")
        RECONSTRUCTION = "reconstruction", gettext_lazy("Реконструкция облака точек")
        CALIBRATION = "calibration", gettext_lazy("Калибровка")

    class Status(models.TextChoices):
        PREPARING = "preparing", gettext_lazy("Подготовка")
        RUNNING = "running", gettext_lazy("Идёт запись")
        COMPLETED = "completed", gettext_lazy("Завершена")
        PARTIAL = "partial", gettext_lazy("Завершена частично")
        FAILED = "failed", gettext_lazy("Ошибка")
        CANCELLED = "cancelled", gettext_lazy("Отменена")

    class SyncMode(models.TextChoices):
        SOFTWARE = "software", gettext_lazy("Программная (по меткам времени)")
        HARDWARE = "hardware", gettext_lazy("Аппаратная (по сигналу синхронизации)")
        NONE = "none", gettext_lazy("Без синхронизации")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="multi_camera_sessions",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    name = models.CharField(gettext_lazy("Название"), max_length=200, blank=True)
    mode = models.CharField(gettext_lazy("Режим"), max_length=20, choices=Mode.choices, default=Mode.MANUAL)
    status = models.CharField(gettext_lazy("Статус"), max_length=20, choices=Status.choices, default=Status.PREPARING)
    sync_mode = models.CharField(
        gettext_lazy("Синхронизация"),
        max_length=20,
        choices=SyncMode.choices,
        default=SyncMode.SOFTWARE,
        help_text=gettext_lazy("Аппаратная — только если все камеры её поддерживают и подключены к линии синхронизации."),
    )
    species = models.ForeignKey(
        "core.Species",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="multi_camera_sessions",
        verbose_name=gettext_lazy("Вид"),
    )
    location = models.ForeignKey(
        "core.Location",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="multi_camera_sessions",
        verbose_name=gettext_lazy("Локация"),
    )
    operator = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="multi_camera_sessions",
        verbose_name=gettext_lazy("Оператор"),
    )
    comment = models.TextField(gettext_lazy("Комментарий"), blank=True)
    params_json = models.JSONField(
        gettext_lazy("Параметры"),
        default=dict,
        blank=True,
        help_text=gettext_lazy("fps, duration_max_sec, kind (rgb_video/depth_video/rgb_plus_depth), и т.д."),
    )
    started_at = models.DateTimeField(gettext_lazy("Начало"), null=True, blank=True)
    finished_at = models.DateTimeField(gettext_lazy("Окончание"), null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    storage_prefix = models.CharField(
        gettext_lazy("Префикс хранилища"),
        max_length=512,
        blank=True,
        help_text=gettext_lazy("Относительный путь от MEDIA_ROOT."),
    )
    manifest_path = models.CharField(gettext_lazy("Путь к манифесту"), max_length=1024, blank=True)
    error_message = models.TextField(gettext_lazy("Сообщение об ошибке"), blank=True)

    is_archived = models.BooleanField(gettext_lazy("Архивирована"), default=False)

    history = HistoricalRecords()

    class Meta:
        verbose_name = gettext_lazy("Сессия с нескольких камер")
        verbose_name_plural = gettext_lazy("Сессии с нескольких камер")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "status", "-created_at"], name="mcs_tenant_status_idx"),
            models.Index(fields=["tenant", "mode"], name="mcs_tenant_mode_idx"),
        ]

    def __str__(self):
        label = self.name or f"multi-session-{self.id}"
        return f"{label} [{self.get_status_display()}]"

    def save(self, *args, **kwargs):
        if not self.storage_prefix:
            self.storage_prefix = f"multi_camera_sessions/{self.id}"
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        for field_name in ("species", "location"):
            obj = getattr(self, field_name, None)
            if obj is None:
                continue
            obj_tenant_id = getattr(obj, "tenant_id", None)
            if obj_tenant_id is None:
                continue
            if obj_tenant_id != self.tenant_id:
                raise ValidationError({field_name: gettext('{field_name} принадлежит другому хозяйству.').format(field_name=field_name)})


# ---------------------------------------------------------------------------
# RecordingSession — одна запись с одной камеры (видео/depth-video/sync).
# ---------------------------------------------------------------------------
class RecordingSession(models.Model):
    """
    Одна непрерывная запись видео (и/или depth-sequence) с одной камеры.

    Может существовать сама по себе (привязана к CameraSession) или быть
    частью MultiCameraSession (несколько камер пишут одновременно).
    """

    class Kind(models.TextChoices):
        RGB_VIDEO = "rgb_video", gettext_lazy("RGB видео")
        DEPTH_VIDEO = "depth_video", gettext_lazy("Последовательность глубины")
        RGB_PLUS_DEPTH = "rgb_plus_depth", "RGB + Depth"
        IR_VIDEO = "ir_video", gettext_lazy("ИК видео")

    class Status(models.TextChoices):
        PENDING = "pending", gettext_lazy("Ожидает")
        RUNNING = "running", gettext_lazy("Идёт запись")
        STOPPING = "stopping", gettext_lazy("Остановка")
        COMPLETED = "completed", gettext_lazy("Завершена")
        PARTIAL = "partial", gettext_lazy("Завершена частично")
        FAILED = "failed", gettext_lazy("Ошибка")
        CANCELLED = "cancelled", gettext_lazy("Отменена")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="recording_sessions",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    camera = models.ForeignKey(
        CameraDevice,
        on_delete=models.PROTECT,
        related_name="recording_sessions",
        verbose_name=gettext_lazy("Камера"),
    )
    camera_session = models.ForeignKey(
        CameraSession,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="recordings",
        verbose_name=gettext_lazy("Сессия съёмки"),
        help_text=gettext_lazy("Можно привязать к сессии съёмки для группировки."),
    )
    multi_session = models.ForeignKey(
        MultiCameraSession,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="recordings",
        verbose_name=gettext_lazy("Сессия с нескольких камер"),
    )

    kind = models.CharField(gettext_lazy("Тип"), max_length=20, choices=Kind.choices, default=Kind.RGB_VIDEO)
    status = models.CharField(gettext_lazy("Статус"), max_length=20, choices=Status.choices, default=Status.PENDING)
    backend = models.CharField(
        gettext_lazy("Способ записи"),
        max_length=50,
        blank=True,
        help_text=gettext_lazy("opencv-mp4, png-sequence, sdk-native, и т.д."),
    )

    # Параметры
    fps_target = models.PositiveSmallIntegerField(gettext_lazy("FPS (запрошено)"), default=15)
    fps_actual = models.FloatField(gettext_lazy("FPS (фактический)"), null=True, blank=True)
    width = models.PositiveIntegerField(gettext_lazy("Ширина"), null=True, blank=True)
    height = models.PositiveIntegerField(gettext_lazy("Высота"), null=True, blank=True)
    duration_max_sec = models.PositiveIntegerField(gettext_lazy("Лимит длительности (сек)"), null=True, blank=True)
    frames_max = models.PositiveIntegerField(gettext_lazy("Лимит кадров"), null=True, blank=True)

    # Результаты
    frames_count = models.PositiveIntegerField(gettext_lazy("Кадров записано"), default=0)
    rgb_frames_count = models.PositiveIntegerField(gettext_lazy("RGB-кадров"), default=0)
    depth_frames_count = models.PositiveIntegerField(gettext_lazy("Кадров глубины"), default=0)
    duration_sec = models.FloatField(gettext_lazy("Длительность (сек)"), null=True, blank=True)
    size_bytes = models.PositiveBigIntegerField(gettext_lazy("Размер (байт)"), null=True, blank=True)
    checksum_sha256 = models.CharField(gettext_lazy("SHA-256 RGB-файла"), max_length=64, blank=True)

    # Хранение
    storage_prefix = models.CharField(gettext_lazy("Префикс хранилища"), max_length=512, blank=True)
    rgb_file_path = models.CharField(gettext_lazy("Путь к RGB-файлу"), max_length=1024, blank=True)
    depth_dir_path = models.CharField(gettext_lazy("Путь к папке кадров глубины"), max_length=1024, blank=True)
    manifest_path = models.CharField(gettext_lazy("Путь к manifest.json"), max_length=1024, blank=True)

    started_at = models.DateTimeField(gettext_lazy("Начало"), null=True, blank=True)
    finished_at = models.DateTimeField(gettext_lazy("Окончание"), null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # Worker tracking (только для активных записей; для архива — пусто)
    worker_id = models.CharField(gettext_lazy("ID обработчика"), max_length=100, blank=True)
    error_message = models.TextField(gettext_lazy("Сообщение об ошибке"), blank=True)
    partial_errors = models.JSONField(gettext_lazy("Несмертельные ошибки"), default=list, blank=True)

    metadata_json = models.JSONField(gettext_lazy("Метаданные"), default=dict, blank=True)
    is_mock = models.BooleanField(gettext_lazy("Записано имитацией камеры"), default=False)

    history = HistoricalRecords()

    class Meta:
        verbose_name = gettext_lazy("Запись видео")
        verbose_name_plural = gettext_lazy("Записи видео")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "status", "-created_at"], name="rec_tenant_status_idx"),
            models.Index(fields=["tenant", "camera"], name="rec_tenant_camera_idx"),
            models.Index(fields=["tenant", "multi_session"], name="rec_tenant_multi_idx"),
        ]

    def __str__(self):
        return gettext("Запись ({kind}, {status}) {id}").format(
            kind=self.get_kind_display(), status=self.get_status_display(), id=self.id)

    def save(self, *args, **kwargs):
        if not self.storage_prefix:
            self.storage_prefix = f"recordings/{self.id}"
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.camera_id and self.camera.tenant_id != self.tenant_id:
            raise ValidationError({"camera": gettext("Камера принадлежит другому хозяйству.")})
        if self.camera_session_id and self.camera_session.tenant_id != self.tenant_id:
            raise ValidationError({"camera_session": gettext("Сессия съёмки принадлежит другому хозяйству.")})
        if self.multi_session_id and self.multi_session.tenant_id != self.tenant_id:
            raise ValidationError({"multi_session": gettext("Сессия с нескольких камер принадлежит другому хозяйству.")})
        for field_name in ("rgb_file_path", "depth_dir_path", "manifest_path", "storage_prefix"):
            v = getattr(self, field_name, "")
            if v:
                normalized = str(v).replace("\\", "/")
                if normalized.startswith("/") or ".." in normalized.split("/"):
                    raise ValidationError({field_name: gettext("Недопустимый путь (path traversal).")})


# ---------------------------------------------------------------------------
# MultiCameraSessionDevice — связь камеры с multi-camera сессией.
# ---------------------------------------------------------------------------
class MultiCameraSessionDevice(models.Model):
    """
    Одна камера в multi-camera сессии. Связана с её RecordingSession.

    Per-device offset_ms даёт оператору понять, как сильно отстают/опережают
    кадры этой камеры относительно общего старта (для software sync).
    """

    class Status(models.TextChoices):
        PENDING = "pending", gettext_lazy("Ожидает")
        RUNNING = "running", gettext_lazy("Идёт запись")
        COMPLETED = "completed", gettext_lazy("Завершена")
        PARTIAL = "partial", gettext_lazy("Частично")
        FAILED = "failed", gettext_lazy("Ошибка")
        CANCELLED = "cancelled", gettext_lazy("Отменена")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="multi_camera_devices",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    multi_session = models.ForeignKey(
        MultiCameraSession,
        on_delete=models.CASCADE,
        related_name="devices",
        verbose_name=gettext_lazy("Сессия с нескольких камер"),
    )
    camera = models.ForeignKey(
        CameraDevice,
        on_delete=models.PROTECT,
        related_name="multi_camera_links",
        verbose_name=gettext_lazy("Камера"),
    )
    recording = models.OneToOneField(
        RecordingSession,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="multi_camera_link",
        verbose_name="Recording",
    )
    status = models.CharField(
        gettext_lazy("Статус"),
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    start_offset_ms = models.FloatField(
        gettext_lazy("Смещение старта (мс)"),
        null=True,
        blank=True,
        help_text=gettext_lazy("Сколько миллисекунд прошло от общего старта до начала записи этой камеры."),
    )
    avg_frame_offset_ms = models.FloatField(
        gettext_lazy("Средний сдвиг кадров (мс)"),
        null=True,
        blank=True,
        help_text=gettext_lazy("Только для программной синхронизации — оценка по меткам времени."),
    )
    error_message = models.TextField(gettext_lazy("Сообщение об ошибке"), blank=True)

    class Meta:
        verbose_name = gettext_lazy("Камера сессии с нескольких камер")
        verbose_name_plural = gettext_lazy("Камеры сессий с нескольких камер")
        ordering = ["multi_session", "camera"]
        constraints = [
            models.UniqueConstraint(
                fields=["multi_session", "camera"],
                name="multi_session_camera_unique",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "multi_session"], name="mcsd_tenant_ms_idx"),
        ]

    def __str__(self):
        return f"{self.multi_session_id}/{self.camera_id} [{self.get_status_display()}]"

    def clean(self):
        super().clean()
        if self.multi_session_id and self.multi_session.tenant_id != self.tenant_id:
            raise ValidationError({"multi_session": gettext("Сессия принадлежит другому хозяйству.")})
        if self.camera_id and self.camera.tenant_id != self.tenant_id:
            raise ValidationError({"camera": gettext("Камера принадлежит другому хозяйству.")})
