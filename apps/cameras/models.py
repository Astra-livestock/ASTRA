"""
Модели для учёта камер, сессий съёмки, RGB/depth-снимков и облаков точек.

Архитектурные принципы (см. ARCHITECTURE_v4.5.md):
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
from simple_history.models import HistoricalRecords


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
        WEBCAM = "webcam", "USB Webcam (UVC)"
        RTSP = "rtsp", "IP-камера (RTSP)"
        # Видеофайл «как камера» — для демонстрации без железа. Кадры
        # читаются по кругу из локального mp4/avi/mov.
        VIDEO_FILE = "video_file", "Локальный видеофайл (демо-источник)"
        MOCK = "mock", "Симулятор (только для тестов/CI)"

    class Status(models.TextChoices):
        UNKNOWN = "unknown", "Неизвестно"
        ONLINE = "online", "Подключена"
        OFFLINE = "offline", "Отключена"
        ERROR = "error", "Ошибка"
        BUSY = "busy", "Занята операцией"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="cameras",
        verbose_name="Хозяйство",
    )

    name = models.CharField("Название", max_length=200)
    kind = models.CharField("Тип", max_length=30, choices=Kind.choices)
    serial_number = models.CharField(
        "Серийный номер",
        max_length=100,
        blank=True,
        help_text="Серийник из SDK; для mock — произвольный.",
    )
    agent_id = models.CharField(
        "Идентификатор camera-agent",
        max_length=100,
        blank=True,
        help_text=(
            "ID локального camera-agent, к которому физически подключена камера. "
            "Web-сервер не имеет прямого USB-доступа — команды идут через агента."
        ),
    )
    location = models.ForeignKey(
        "core.Location",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cameras",
        verbose_name="Локация",
    )
    species = models.ForeignKey(
        "core.Species",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cameras",
        verbose_name="Целевой вид (опционально)",
    )

    # SDK / capabilities
    supports_rgb = models.BooleanField("RGB", default=True)
    supports_depth = models.BooleanField("Depth", default=False)
    supports_point_cloud = models.BooleanField("Облако точек", default=False)
    supports_imu = models.BooleanField("IMU", default=False)
    sdk_version = models.CharField("Версия SDK", max_length=50, blank=True)

    # Опциональные параметры по умолчанию (могут быть переопределены в сессии)
    default_resolution = models.CharField(
        "Разрешение по умолчанию",
        max_length=30,
        blank=True,
        help_text='Напр. "1920x1080" или "HD720".',
    )
    default_fps = models.PositiveSmallIntegerField("FPS по умолчанию", null=True, blank=True)

    # Состояние (обновляется агентом через heartbeat)
    status = models.CharField(
        "Статус",
        max_length=20,
        choices=Status.choices,
        default=Status.UNKNOWN,
    )
    last_heartbeat_at = models.DateTimeField("Последний heartbeat", null=True, blank=True)
    last_error = models.TextField("Последняя ошибка", blank=True)

    # Конфигурация (intrinsics/extrinsics, кастомные параметры SDK)
    config_json = models.JSONField("Конфигурация", default=dict, blank=True)

    is_active = models.BooleanField("Активна", default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = "Камера"
        verbose_name_plural = "Камеры"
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
        MANUAL = "manual", "Ручная съёмка"
        AUTO = "auto", "Автоматическая"
        SCHEDULED = "scheduled", "По расписанию"
        COUNTING = "counting", "Проход животных (подсчёт)"
        HEALTH = "health", "Оценка состояния"

    class Status(models.TextChoices):
        DRAFT = "draft", "Черновик"
        RUNNING = "running", "Идёт съёмка"
        COMPLETED = "completed", "Завершена"
        CANCELLED = "cancelled", "Отменена"
        FAILED = "failed", "Ошибка"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="camera_sessions",
        verbose_name="Хозяйство",
    )
    camera = models.ForeignKey(
        CameraDevice,
        on_delete=models.PROTECT,
        related_name="sessions",
        verbose_name="Камера",
    )
    name = models.CharField("Название сессии", max_length=200, blank=True)
    mode = models.CharField("Режим", max_length=20, choices=Mode.choices, default=Mode.MANUAL)
    status = models.CharField("Статус", max_length=20, choices=Status.choices, default=Status.DRAFT)

    species = models.ForeignKey(
        "core.Species",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="camera_sessions",
        verbose_name="Вид",
    )
    animal = models.ForeignKey(
        "core.Animal",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="camera_sessions",
        verbose_name="Животное (если известно)",
    )
    location = models.ForeignKey(
        "core.Location",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="camera_sessions",
        verbose_name="Локация",
    )
    operator = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="camera_sessions",
        verbose_name="Оператор",
    )

    comment = models.TextField("Комментарий", blank=True)
    params_json = models.JSONField(
        "Параметры съёмки",
        default=dict,
        blank=True,
        help_text="Resolution, fps, exposure, gain, depth_mode, и т.д.",
    )

    started_at = models.DateTimeField("Начало", null=True, blank=True)
    finished_at = models.DateTimeField("Окончание", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    storage_prefix = models.CharField(
        "Префикс хранилища",
        max_length=512,
        blank=True,
        help_text="Относительный путь от MEDIA_ROOT/S3_BUCKET. Заполняется автоматически.",
    )

    is_archived = models.BooleanField("Архивирована", default=False)

    history = HistoricalRecords()

    class Meta:
        verbose_name = "Сессия съёмки"
        verbose_name_plural = "Сессии съёмки"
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
                    {field_name: f"{field_name} принадлежит другому хозяйству."},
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
        RGB = "rgb", "RGB-фото"
        DEPTH = "depth", "Depth-карта"
        POINT_MAP = "point_map", "Карта точек (визуализация)"
        IR = "ir", "ИК-кадр"
        MASK = "mask", "Маска сегментации"
        PREVIEW = "preview", "Превью"
        DETECTION_OVERLAY = "detection_overlay", "Кадр с детекциями"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="captures",
        verbose_name="Хозяйство",
    )
    session = models.ForeignKey(
        CameraSession,
        on_delete=models.PROTECT,
        related_name="captures",
        verbose_name="Сессия",
    )
    camera = models.ForeignKey(
        CameraDevice,
        on_delete=models.PROTECT,
        related_name="captures",
        verbose_name="Камера",
    )
    animal = models.ForeignKey(
        "core.Animal",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="captures",
        verbose_name="Животное",
    )

    kind = models.CharField("Тип", max_length=30, choices=Kind.choices)
    file_path = models.CharField(
        "Путь к файлу",
        max_length=1024,
        help_text="Относительно MEDIA_ROOT/S3_BUCKET. Абсолютные пути запрещены.",
    )
    mime_type = models.CharField("MIME-тип", max_length=100, blank=True)
    file_format = models.CharField("Формат", max_length=20, blank=True)
    size_bytes = models.PositiveBigIntegerField("Размер (байт)", null=True, blank=True)
    checksum_sha256 = models.CharField("SHA-256", max_length=64, blank=True)
    width = models.PositiveIntegerField("Ширина", null=True, blank=True)
    height = models.PositiveIntegerField("Высота", null=True, blank=True)

    captured_at = models.DateTimeField("Время съёмки", db_index=True)
    frame_index = models.PositiveIntegerField(
        "Номер кадра в сессии",
        null=True,
        blank=True,
        help_text="Для серий и видеозаписей.",
    )

    source_capture = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="derived_captures",
        verbose_name="Исходный снимок",
        help_text="Для производных кадров (визуализация глубины из depth, и т.д.).",
    )

    metadata_json = models.JSONField(
        "Метаданные",
        default=dict,
        blank=True,
        help_text="Intrinsics, extrinsics, exposure, gain, distance_units, model_version, mock_flag.",
    )

    is_mock = models.BooleanField(
        "Сгенерировано mock-адаптером",
        default=False,
        help_text="True → результат не должен использоваться для production-выводов.",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Снимок"
        verbose_name_plural = "Снимки"
        ordering = ["-captured_at"]
        indexes = [
            models.Index(fields=["tenant", "session", "kind"], name="capture_sess_kind_idx"),
            models.Index(fields=["tenant", "animal", "-captured_at"], name="capture_animal_idx"),
            models.Index(fields=["tenant", "kind", "-captured_at"], name="capture_kind_idx"),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} {self.captured_at:%Y-%m-%d %H:%M:%S}"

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
                                f"Поле {f} нельзя изменять у существующего Capture (иммутабельно).",
                            )
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.session_id and self.session.tenant_id != self.tenant_id:
            raise ValidationError({"session": "Сессия принадлежит другому хозяйству."})
        if self.camera_id and self.camera.tenant_id != self.tenant_id:
            raise ValidationError({"camera": "Камера принадлежит другому хозяйству."})
        if self.animal_id and self.animal.tenant_id != self.tenant_id:
            raise ValidationError({"animal": "Животное принадлежит другому хозяйству."})
        # Защита от path traversal.
        if self.file_path:
            normalized = self.file_path.replace("\\", "/")
            if normalized.startswith("/") or ".." in normalized.split("/"):
                raise ValidationError({"file_path": "Недопустимый путь (path traversal)."})

    def delete(self, *args, **kwargs):
        raise ValueError("Удаление Capture запрещено. Используйте архивирование сессии.")


# ---------------------------------------------------------------------------
# PointCloud — облако точек (raw или reconstructed).
# ---------------------------------------------------------------------------
class PointCloud(models.Model):
    """
    Облако точек (3D). Хранится в PLY/PCD/NPY. Связано с сессией и (опционально)
    с RGB/depth-снимками, из которых построено.
    """

    class Kind(models.TextChoices):
        RAW = "raw", "Сырое"
        RECONSTRUCTED = "reconstructed", "Восстановленное"
        DOWNSAMPLED = "downsampled", "Прореженное"
        FILTERED = "filtered", "Отфильтрованное"
        MESHED = "meshed", "Меш"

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
        verbose_name="Хозяйство",
    )
    session = models.ForeignKey(
        CameraSession,
        on_delete=models.PROTECT,
        related_name="point_clouds",
        verbose_name="Сессия",
    )
    camera = models.ForeignKey(
        CameraDevice,
        on_delete=models.PROTECT,
        related_name="point_clouds",
        verbose_name="Камера",
    )
    animal = models.ForeignKey(
        "core.Animal",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="point_clouds",
        verbose_name="Животное",
    )

    kind = models.CharField("Тип", max_length=20, choices=Kind.choices, default=Kind.RAW)
    file_format = models.CharField("Формат", max_length=10, choices=Format.choices, default=Format.PLY)
    file_path = models.CharField("Путь к файлу", max_length=1024)
    size_bytes = models.PositiveBigIntegerField("Размер (байт)", null=True, blank=True)
    checksum_sha256 = models.CharField("SHA-256", max_length=64, blank=True)
    num_points = models.PositiveBigIntegerField("Количество точек", null=True, blank=True)

    source_rgb = models.ForeignKey(
        Capture,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="point_clouds_from_rgb",
        verbose_name="Исходный RGB",
    )
    source_depth = models.ForeignKey(
        Capture,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="point_clouds_from_depth",
        verbose_name="Исходный depth",
    )
    parent_cloud = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="derived_clouds",
        verbose_name="Исходное облако",
        help_text="Для reconstructed/downsampled — ссылка на raw-облако.",
    )

    captured_at = models.DateTimeField("Время съёмки", db_index=True)

    metadata_json = models.JSONField(
        "Метаданные",
        default=dict,
        blank=True,
        help_text="Intrinsics, extrinsics, voxel_size, выполненные шаги обработки.",
    )

    model_version = models.ForeignKey(
        "cv.ModelVersion",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="point_clouds",
        verbose_name="Версия модели (для reconstructed)",
    )

    is_mock = models.BooleanField("Mock", default=False)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Облако точек"
        verbose_name_plural = "Облака точек"
        ordering = ["-captured_at"]
        indexes = [
            models.Index(fields=["tenant", "session", "kind"], name="pc_sess_kind_idx"),
            models.Index(fields=["tenant", "animal", "-captured_at"], name="pc_animal_idx"),
        ]

    def __str__(self):
        return f"PointCloud {self.kind} {self.id}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            allowed = kwargs.pop("_allow_update", False)
            if not allowed:
                original = PointCloud.objects.filter(pk=self.pk).first()
                if original is not None:
                    for f in ("file_path", "kind", "checksum_sha256", "session_id", "camera_id"):
                        if getattr(original, f) != getattr(self, f):
                            raise ValueError(
                                f"Поле {f} нельзя изменять у существующего PointCloud.",
                            )
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        for field_name in ("session", "camera", "animal"):
            obj = getattr(self, field_name, None)
            if obj is None:
                continue
            if getattr(obj, "tenant_id", None) != self.tenant_id:
                raise ValidationError({field_name: f"{field_name} принадлежит другому хозяйству."})
        if self.file_path:
            normalized = self.file_path.replace("\\", "/")
            if normalized.startswith("/") or ".." in normalized.split("/"):
                raise ValidationError({"file_path": "Недопустимый путь (path traversal)."})

    def delete(self, *args, **kwargs):
        raise ValueError("Удаление PointCloud запрещено.")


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
        MANUAL = "manual", "Ручная запись"
        COUNTING = "counting", "Подсчёт прохода"
        HEALTH = "health", "Оценка состояния"
        RECONSTRUCTION = "reconstruction", "Реконструкция облака точек"
        CALIBRATION = "calibration", "Калибровка"

    class Status(models.TextChoices):
        PREPARING = "preparing", "Подготовка"
        RUNNING = "running", "Идёт запись"
        COMPLETED = "completed", "Завершена"
        PARTIAL = "partial", "Завершена частично"
        FAILED = "failed", "Ошибка"
        CANCELLED = "cancelled", "Отменена"

    class SyncMode(models.TextChoices):
        SOFTWARE = "software", "Программная (timestamps)"
        HARDWARE = "hardware", "Аппаратная (trigger)"
        NONE = "none", "Без синхронизации"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="multi_camera_sessions",
        verbose_name="Хозяйство",
    )
    name = models.CharField("Название", max_length=200, blank=True)
    mode = models.CharField("Режим", max_length=20, choices=Mode.choices, default=Mode.MANUAL)
    status = models.CharField("Статус", max_length=20, choices=Status.choices, default=Status.PREPARING)
    sync_mode = models.CharField(
        "Синхронизация",
        max_length=20,
        choices=SyncMode.choices,
        default=SyncMode.SOFTWARE,
        help_text="HARDWARE — только если все камеры поддерживают и подключены к trigger-пину.",
    )
    species = models.ForeignKey(
        "core.Species",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="multi_camera_sessions",
        verbose_name="Вид",
    )
    location = models.ForeignKey(
        "core.Location",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="multi_camera_sessions",
        verbose_name="Локация",
    )
    operator = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="multi_camera_sessions",
        verbose_name="Оператор",
    )
    comment = models.TextField("Комментарий", blank=True)
    params_json = models.JSONField(
        "Параметры",
        default=dict,
        blank=True,
        help_text="fps, duration_max_sec, kind (rgb_video/depth_video/rgb_plus_depth), и т.д.",
    )
    started_at = models.DateTimeField("Начало", null=True, blank=True)
    finished_at = models.DateTimeField("Окончание", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    storage_prefix = models.CharField(
        "Префикс хранилища",
        max_length=512,
        blank=True,
        help_text="Относительный путь от MEDIA_ROOT.",
    )
    manifest_path = models.CharField("Путь к манифесту", max_length=1024, blank=True)
    error_message = models.TextField("Сообщение об ошибке", blank=True)

    is_archived = models.BooleanField("Архивирована", default=False)

    history = HistoricalRecords()

    class Meta:
        verbose_name = "Multi-camera сессия"
        verbose_name_plural = "Multi-camera сессии"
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
                raise ValidationError({field_name: f"{field_name} принадлежит другому хозяйству."})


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
        RGB_VIDEO = "rgb_video", "RGB видео"
        DEPTH_VIDEO = "depth_video", "Depth последовательность"
        RGB_PLUS_DEPTH = "rgb_plus_depth", "RGB + Depth"
        IR_VIDEO = "ir_video", "ИК видео"

    class Status(models.TextChoices):
        PENDING = "pending", "Ожидает"
        RUNNING = "running", "Идёт запись"
        STOPPING = "stopping", "Остановка"
        COMPLETED = "completed", "Завершена"
        PARTIAL = "partial", "Завершена частично"
        FAILED = "failed", "Ошибка"
        CANCELLED = "cancelled", "Отменена"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="recording_sessions",
        verbose_name="Хозяйство",
    )
    camera = models.ForeignKey(
        CameraDevice,
        on_delete=models.PROTECT,
        related_name="recording_sessions",
        verbose_name="Камера",
    )
    camera_session = models.ForeignKey(
        CameraSession,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="recordings",
        verbose_name="Сессия съёмки",
        help_text="Опционально привязывается к CameraSession для группировки.",
    )
    multi_session = models.ForeignKey(
        MultiCameraSession,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="recordings",
        verbose_name="Multi-camera сессия",
    )

    kind = models.CharField("Тип", max_length=20, choices=Kind.choices, default=Kind.RGB_VIDEO)
    status = models.CharField("Статус", max_length=20, choices=Status.choices, default=Status.PENDING)
    backend = models.CharField(
        "Backend записи",
        max_length=50,
        blank=True,
        help_text="opencv-mp4, png-sequence, sdk-native, и т.д.",
    )

    # Параметры
    fps_target = models.PositiveSmallIntegerField("FPS (запрошено)", default=15)
    fps_actual = models.FloatField("FPS (фактический)", null=True, blank=True)
    width = models.PositiveIntegerField("Ширина", null=True, blank=True)
    height = models.PositiveIntegerField("Высота", null=True, blank=True)
    duration_max_sec = models.PositiveIntegerField("Лимит длительности (сек)", null=True, blank=True)
    frames_max = models.PositiveIntegerField("Лимит кадров", null=True, blank=True)

    # Результаты
    frames_count = models.PositiveIntegerField("Кадров записано", default=0)
    rgb_frames_count = models.PositiveIntegerField("RGB-кадров", default=0)
    depth_frames_count = models.PositiveIntegerField("Depth-кадров", default=0)
    duration_sec = models.FloatField("Длительность (сек)", null=True, blank=True)
    size_bytes = models.PositiveBigIntegerField("Размер (байт)", null=True, blank=True)
    checksum_sha256 = models.CharField("SHA-256 RGB-файла", max_length=64, blank=True)

    # Хранение
    storage_prefix = models.CharField("Префикс хранилища", max_length=512, blank=True)
    rgb_file_path = models.CharField("Путь к RGB-файлу", max_length=1024, blank=True)
    depth_dir_path = models.CharField("Путь к папке depth", max_length=1024, blank=True)
    manifest_path = models.CharField("Путь к manifest.json", max_length=1024, blank=True)

    started_at = models.DateTimeField("Начало", null=True, blank=True)
    finished_at = models.DateTimeField("Окончание", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # Worker tracking (только для активных записей; для архива — пусто)
    worker_id = models.CharField("ID worker'а", max_length=100, blank=True)
    error_message = models.TextField("Сообщение об ошибке", blank=True)
    partial_errors = models.JSONField("Несмертельные ошибки", default=list, blank=True)

    metadata_json = models.JSONField("Метаданные", default=dict, blank=True)
    is_mock = models.BooleanField("Записано mock-адаптером", default=False)

    history = HistoricalRecords()

    class Meta:
        verbose_name = "Запись видео"
        verbose_name_plural = "Записи видео"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "status", "-created_at"], name="rec_tenant_status_idx"),
            models.Index(fields=["tenant", "camera"], name="rec_tenant_camera_idx"),
            models.Index(fields=["tenant", "multi_session"], name="rec_tenant_multi_idx"),
        ]

    def __str__(self):
        return f"Recording {self.kind} {self.status} ({self.id})"

    def save(self, *args, **kwargs):
        if not self.storage_prefix:
            self.storage_prefix = f"recordings/{self.id}"
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.camera_id and self.camera.tenant_id != self.tenant_id:
            raise ValidationError({"camera": "Камера принадлежит другому хозяйству."})
        if self.camera_session_id and self.camera_session.tenant_id != self.tenant_id:
            raise ValidationError({"camera_session": "Сессия съёмки принадлежит другому хозяйству."})
        if self.multi_session_id and self.multi_session.tenant_id != self.tenant_id:
            raise ValidationError({"multi_session": "Multi-camera сессия принадлежит другому хозяйству."})
        for field_name in ("rgb_file_path", "depth_dir_path", "manifest_path", "storage_prefix"):
            v = getattr(self, field_name, "")
            if v:
                normalized = str(v).replace("\\", "/")
                if normalized.startswith("/") or ".." in normalized.split("/"):
                    raise ValidationError({field_name: "Недопустимый путь (path traversal)."})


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
        PENDING = "pending", "Ожидает"
        RUNNING = "running", "Идёт запись"
        COMPLETED = "completed", "Завершена"
        PARTIAL = "partial", "Частично"
        FAILED = "failed", "Ошибка"
        CANCELLED = "cancelled", "Отменена"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="multi_camera_devices",
        verbose_name="Хозяйство",
    )
    multi_session = models.ForeignKey(
        MultiCameraSession,
        on_delete=models.CASCADE,
        related_name="devices",
        verbose_name="Multi-camera сессия",
    )
    camera = models.ForeignKey(
        CameraDevice,
        on_delete=models.PROTECT,
        related_name="multi_camera_links",
        verbose_name="Камера",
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
        "Статус",
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    start_offset_ms = models.FloatField(
        "Смещение старта (мс)",
        null=True,
        blank=True,
        help_text="Сколько мс прошло от глобального start_at до начала записи этой камеры.",
    )
    avg_frame_offset_ms = models.FloatField(
        "Средний дрифт кадров (мс)",
        null=True,
        blank=True,
        help_text="Только для software sync — оценка по timestamps.",
    )
    error_message = models.TextField("Сообщение об ошибке", blank=True)

    class Meta:
        verbose_name = "Камера multi-сессии"
        verbose_name_plural = "Камеры multi-сессий"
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
        return f"{self.multi_session_id}/{self.camera_id} [{self.status}]"

    def clean(self):
        super().clean()
        if self.multi_session_id and self.multi_session.tenant_id != self.tenant_id:
            raise ValidationError({"multi_session": "Сессия принадлежит другому хозяйству."})
        if self.camera_id and self.camera.tenant_id != self.tenant_id:
            raise ValidationError({"camera": "Камера принадлежит другому хозяйству."})
