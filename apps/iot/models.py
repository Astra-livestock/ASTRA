"""
IoT-домен (Phase 3 §B архитектуры v4.5).

Две сущности:
    IoTDevice         — справочник устройств фермы (датчики, контроллеры, болюсы).
                        Mutable: оператор может переименовать, отключить, перевести
                        в обслуживание. Tenant-scoped, RBAC: admin/zootech.

    TelemetryRecord   — измерение/событие от устройства. Immutable: append-only,
                        никаких update/delete (телеметрия — историческая правда).
                        Идемпотентность: UniqueConstraint(device, source_message_id)
                        предотвращает дубли при reconnect MQTT-клиента.

Tenant isolation: оба класса наследуют TenantFKValidationMixin и фильтруют FK
по tenant_id в clean(). На API уровне querysets срезаются TenantFilteredSerializerMixin.

Доступ: права iot:read / iot:write / telemetry:read (единая матрица RBAC).
"""
from __future__ import annotations

import uuid

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy

from apps.core.mixins import TenantFKValidationMixin


class IoTDevice(TenantFKValidationMixin, models.Model):
    """
    Устройство IoT, привязанное к ферме. Используется для:
      * weight scale — автоматические взвешивания
      * temperature/humidity sensor — климат в загоне
      * RFID reader — фиксация перемещений по UHF-ID
      * water meter — учёт воды на загон
      * actuator — кормушка, ворота с дистанционным открытием

    `external_id` — стабильный идентификатор (MAC, серийный номер, EUI-64),
    которым устройство представляется в MQTT. Уникален в рамках tenant.

    `last_seen_at` — обновляется MQTT-консьюмером при каждом валидном сообщении.
    Используется health-dashboard'ом и алертом «датчик молчит более N минут».
    """

    tenant_fk_fields = ["location", "housing_group"]

    class DeviceType(models.TextChoices):
        WEIGHT_SCALE = "weight_scale", gettext_lazy("Весы")
        TEMP_HUMIDITY = "temp_humidity", gettext_lazy("Климат-датчик")
        RFID_READER = "rfid_reader", gettext_lazy("RFID/UHF-ридер")
        WATER_METER = "water_meter", gettext_lazy("Водомер")
        FEEDER = "feeder", gettext_lazy("Кормушка")
        GATE = "gate", gettext_lazy("Ворота")
        BOLUS = "bolus", gettext_lazy("Болюс (in-rumen)")
        OTHER = "other", gettext_lazy("Прочее")

    class Status(models.TextChoices):
        ACTIVE = "active", gettext_lazy("Активно")
        OFFLINE = "offline", gettext_lazy("Не выходит на связь")
        MAINTENANCE = "maintenance", gettext_lazy("Обслуживание")
        DECOMMISSIONED = "decommissioned", gettext_lazy("Выведено из эксплуатации")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    external_id = models.CharField(
        gettext_lazy("Внешний ID"),
        max_length=128,
        help_text=gettext_lazy("MAC / серийный номер / EUI-64 — стабильный ID устройства."),
    )
    name = models.CharField(gettext_lazy("Название"), max_length=200)
    device_type = models.CharField(
        gettext_lazy("Тип"),
        max_length=30,
        choices=DeviceType.choices,
    )
    status = models.CharField(
        gettext_lazy("Статус"),
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
        db_index=True,
    )
    location = models.ForeignKey(
        "core.Location",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="iot_devices",
        verbose_name=gettext_lazy("Локация"),
    )
    housing_group = models.ForeignKey(
        "core.HousingGroup",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="iot_devices",
        verbose_name=gettext_lazy("Группа"),
    )
    firmware_version = models.CharField(gettext_lazy("Прошивка"), max_length=50, blank=True)
    last_seen_at = models.DateTimeField(
        gettext_lazy("Последняя связь"),
        null=True,
        blank=True,
        db_index=True,
        help_text=gettext_lazy("Обновляется при каждом успешном MQTT-сообщении от устройства."),
    )
    metadata = models.JSONField(
        gettext_lazy("Доп. данные"),
        default=dict,
        blank=True,
        help_text=gettext_lazy("Свободные поля: модель, поставщик, IP, RTSP-URL и т.д."),
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="iot_devices",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = gettext_lazy("Устройство IoT")
        verbose_name_plural = gettext_lazy("Устройства IoT")
        ordering = ["-created_at"]
        constraints = [
            # Один external_id может встречаться в нескольких tenant'ах
            # (разные фермы покупают одинаковые датчики), но не дважды у одного.
            models.UniqueConstraint(
                fields=["tenant", "external_id"],
                name="iot_device_unique_tenant_external_id",
            ),
        ]
        indexes = [
            # Hot-path: dashboard выбирает offline-устройства, сортирует по last_seen.
            models.Index(
                fields=["tenant", "status", "-last_seen_at"],
                name="iot_device_tenant_status_idx",
            ),
        ]

    def __str__(self):
        return f"{self.name} [{self.get_device_type_display()}]"


class TelemetryRecord(TenantFKValidationMixin, models.Model):
    """
    Одно телеметрическое сообщение от устройства. Append-only, immutable.

    Идемпотентность: UniqueConstraint(device, source_message_id) — повторная
    доставка того же MQTT-сообщения (дубль из-за QoS 1 или reconnect) не создаст
    дубликат записи. `source_message_id` — UUID, генерируемый устройством или
    MQTT v5 Properties.MessageExpiryInterval-derived id.

    Не наследует BaseEvent: телеметрия — не доменное событие животного,
    у неё нет correction policy. Это отдельный класс с собственной семантикой.
    """

    tenant_fk_fields = ["device"]

    class MetricType(models.TextChoices):
        WEIGHT_KG = "weight_kg", gettext_lazy("Вес, кг")
        TEMP_C = "temp_c", gettext_lazy("Температура, °C")
        HUMIDITY = "humidity_pct", gettext_lazy("Влажность, %")
        WATER_L = "water_l", gettext_lazy("Вода, л")
        FEED_KG = "feed_kg", gettext_lazy("Корм, кг")
        RFID_SCAN = "rfid_scan", gettext_lazy("RFID-скан")
        HEARTRATE_BPM = "heartrate_bpm", gettext_lazy("Пульс, уд/мин")
        ALERT = "alert", gettext_lazy("Тревога")
        OTHER = "other", gettext_lazy("Прочее")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    device = models.ForeignKey(
        IoTDevice,
        on_delete=models.PROTECT,
        related_name="telemetry",
        verbose_name=gettext_lazy("Устройство"),
    )
    metric = models.CharField(
        gettext_lazy("Метрика"),
        max_length=30,
        choices=MetricType.choices,
        db_index=True,
    )
    # value_numeric хранит численные показания (вес, температура).
    # value_text хранит RFID-теги, alert-codes и прочее категориальное.
    # Один из двух заполнен; кросс-валидация в clean().
    value_numeric = models.DecimalField(
        gettext_lazy("Численное значение"),
        max_digits=18,
        decimal_places=6,
        null=True,
        blank=True,
    )
    value_text = models.CharField(
        gettext_lazy("Текстовое значение"),
        max_length=200,
        blank=True,
    )
    unit = models.CharField(
        gettext_lazy("Единица"),
        max_length=20,
        blank=True,
        help_text=gettext_lazy("kg, C, %, l и т.д. Дублирует MetricType для удобства SI-конверсий."),
    )
    raw_payload = models.JSONField(
        gettext_lazy("Сырое сообщение"),
        default=dict,
        blank=True,
        help_text=gettext_lazy("Декодированный JSON MQTT-payload для диагностики."),
    )
    source_message_id = models.CharField(
        gettext_lazy("Идемпотентный ID"),
        max_length=128,
        db_index=True,
        help_text=gettext_lazy("UUID из MQTT v5 Properties.UserProperty 'message_id'. "
                  "Дедупликация через UniqueConstraint(device, source_message_id)."),
    )
    measured_at = models.DateTimeField(
        gettext_lazy("Время измерения (с устройства)"),
        help_text=gettext_lazy("Момент измерения по часам устройства. Может расходиться "
                  "с received_at из-за NTP-дрифта или offline-буфера датчика."),
    )
    received_at = models.DateTimeField(
        gettext_lazy("Время приёма брокером"),
        default=timezone.now,
        db_index=True,
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="telemetry_records",
        verbose_name=gettext_lazy("Хозяйство"),
    )

    class Meta:
        verbose_name = gettext_lazy("Запись телеметрии")
        verbose_name_plural = gettext_lazy("Записи телеметрии")
        ordering = ["-measured_at"]
        constraints = [
            # Идемпотентность ingestion: повторная доставка одного MQTT-сообщения
            # (например, после reconnect MQTT-клиента и redelivery QoS 1) не создаст
            # дубль в таблице. На MQTT-уровне message_id заполняется устройством.
            models.UniqueConstraint(
                fields=["device", "source_message_id"],
                name="telemetry_unique_device_message",
            ),
        ]
        indexes = [
            # Hot-path: real-time dashboard для одной фермы по конкретной метрике.
            models.Index(
                fields=["tenant", "metric", "-measured_at"],
                name="telemetry_tenant_metric_idx",
            ),
            # Hot-path: history-view одного устройства за период.
            models.Index(
                fields=["device", "-measured_at"],
                name="telemetry_device_time_idx",
            ),
        ]

    def __str__(self):
        val = self.value_numeric if self.value_numeric is not None else self.value_text
        return f"{self.device} · {self.metric}={val} @ {self.measured_at:%Y-%m-%d %H:%M}"

    # ----- Immutability enforcement (§3.2 архитектуры — append-only event log) -----

    def save(self, *args, **kwargs):
        # _state.adding=True для свежих инстансов, False — для подгруженных.
        # При попытке save() уже сохранённой записи без явного _allow_update
        # — отказ. Семантика идентична BaseEvent.save().
        if self.pk and not self._state.adding:
            allowed = kwargs.pop("_allow_update", False)
            if not allowed:
                raise ValueError(
                    gettext("TelemetryRecord immutable. Append новой записью.")
                )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError(gettext("Удаление TelemetryRecord запрещено (audit trail)."))

    def clean(self):
        super().clean()
        # Хотя бы одно из value_numeric / value_text обязательно.
        from django.core.exceptions import ValidationError
        has_num = self.value_numeric is not None
        has_txt = bool(self.value_text)
        if not has_num and not has_txt:
            raise ValidationError(
                gettext("TelemetryRecord должен иметь value_numeric или value_text.")
            )
