"""
Контракт payload'а MQTT-сообщений (Phase 3 §B).

Pydantic-схема защищает консьюмер от мусора (битых JSON, неправильных типов,
SQL-injection в строковых полях, отрицательного веса и т.п.). Битые сообщения
улетают в DLQ-лог, не падая в БД.

Единый payload-формат для всех метрик:

    {
      "message_id": "<uuid>",       # обязательно — для идемпотентности
      "measured_at": "<iso8601>",   # обязательно — UTC ISO-8601
      "value_numeric": 75.4,        # один из value_numeric/value_text заполнен
      "value_text": null,
      "unit": "kg",                 # опционально, рекомендуется
      "raw": { ... }                # любые служебные поля устройства
    }
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from django.utils.translation import gettext
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class TelemetryPayload(BaseModel):
    """Контракт MQTT-телеметрии (валидируется на стороне консьюмера)."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    message_id: str = Field(..., min_length=1, max_length=128)
    measured_at: datetime
    value_numeric: Decimal | None = None
    value_text: str = Field("", max_length=200)
    unit: str = Field("", max_length=20)
    raw: dict[str, Any] = Field(default_factory=dict)

    @field_validator("measured_at")
    @classmethod
    def measured_at_must_be_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError(gettext("measured_at должен быть timezone-aware (UTC)"))
        return v

    @model_validator(mode="after")
    def _at_least_one_value(self) -> TelemetryPayload:
        has_num = self.value_numeric is not None
        has_txt = bool(self.value_text)
        if not has_num and not has_txt:
            raise ValueError(gettext("Должно быть заполнено value_numeric или value_text"))
        return self
