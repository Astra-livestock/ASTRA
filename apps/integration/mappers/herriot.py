"""
Mapper-слой ВетИС / Хорриот (TABLE 8 v4.5).

Преобразует Django ORM-объекты в Pydantic-модели для отправки в API Хорриот.
Pydantic валидирует структуру и обязательные поля ДО постановки в Outbox —
если payload некорректен, событие даже не попадёт в очередь интеграции.

Ключевые принципы:
- Версионирование через имя класса: HerriotAnimalPayload (= v2 на момент v4.5)
- Все поля типизированы; обязательные/опциональные явно различимы
- Никакой бизнес-логики в мапперах: только перенос данных
- Унифицированные форматы: даты ISO-8601, deciaml как str
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


# ---------------------------------------------------------------------------
# Pydantic-схемы Хорриот v2
# ---------------------------------------------------------------------------


class _HerriotBase(BaseModel):
    """Общий конфиг для всех Хорриот-payload'ов."""

    model_config = ConfigDict(
        # Запрещаем неизвестные поля — payload должен быть строгим контрактом.
        extra="forbid",
        # str ↔ Decimal автоконверсия
        arbitrary_types_allowed=False,
        # Сериализация дат в ISO-формат при .model_dump_json()
        ser_json_timedelta="iso8601",
    )

    @staticmethod
    def _date_to_iso(value: date | datetime | str | None) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, str):
            return value
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, date):
            return value.isoformat()
        raise ValueError(f"Cannot serialize {value!r} as ISO date")


class HerriotAnimalPayload(_HerriotBase):
    """Регистрация / обновление животного."""

    animal_id: str = Field(..., description="Локальный UUID")
    inventory_number: str = Field(..., min_length=1, max_length=64)
    species_code: str = Field(..., min_length=1, max_length=32)
    breed_code: Optional[str] = Field(None, max_length=64)
    sex: str = Field(..., pattern="^(male|female)$")
    date_of_birth: str = Field(..., description="ISO date YYYY-MM-DD")
    name: Optional[str] = Field(None, max_length=200)
    mother_uin: Optional[str] = Field(None, max_length=64)
    father_uin: Optional[str] = Field(None, max_length=64)

    @field_validator("date_of_birth", mode="before")
    @classmethod
    def _coerce_date(cls, v):
        return _HerriotBase._date_to_iso(v)


class HerriotIdentifierPayload(_HerriotBase):
    """Регистрация средства маркирования."""

    identifier_id: str
    animal_id: str
    identifier_type: str = Field(..., max_length=30)
    value: str = Field(..., min_length=1, max_length=100)
    applied_at: str
    location_on_body: Optional[str] = Field(None, max_length=50)

    @field_validator("applied_at", mode="before")
    @classmethod
    def _coerce_date(cls, v):
        return _HerriotBase._date_to_iso(v)


class HerriotWeighingPayload(_HerriotBase):
    """Регистрация взвешивания."""

    event_id: str
    animal_id: str
    animal_inv: str = Field(..., min_length=1)
    weight_kg: str = Field(..., description="Decimal as string for precision")
    event_date: str

    @field_validator("event_date", mode="before")
    @classmethod
    def _coerce_date(cls, v):
        return _HerriotBase._date_to_iso(v)

    @field_validator("weight_kg", mode="before")
    @classmethod
    def _coerce_weight(cls, v):
        if v is None:
            raise ValueError("weight_kg is required")
        if isinstance(v, Decimal):
            return str(v)
        return str(v)


class HerriotTransferPayload(_HerriotBase):
    """Регистрация перемещения."""

    event_id: str
    animal_id: str
    animal_inv: str
    from_group_id: Optional[str] = None
    to_group_id: str
    event_date: str

    @field_validator("event_date", mode="before")
    @classmethod
    def _coerce_date(cls, v):
        return _HerriotBase._date_to_iso(v)


class HerriotCullingPayload(_HerriotBase):
    """Регистрация выбраковки/выбытия."""

    event_id: str
    animal_id: str
    animal_inv: str
    reason: str = Field(..., max_length=64)
    event_date: str

    @field_validator("event_date", mode="before")
    @classmethod
    def _coerce_date(cls, v):
        return _HerriotBase._date_to_iso(v)


class HerriotVetEventPayload(_HerriotBase):
    """Регистрация ветеринарного события."""

    event_id: str
    animal_id: str
    animal_inv: str
    action_type: str
    drug_id: Optional[str] = None
    dose: Optional[str] = Field(None, max_length=100)
    event_date: str

    @field_validator("event_date", mode="before")
    @classmethod
    def _coerce_date(cls, v):
        return _HerriotBase._date_to_iso(v)


# ---------------------------------------------------------------------------
# Mapper-функции: ORM → Pydantic
# ---------------------------------------------------------------------------


def map_animal_to_herriot(animal) -> HerriotAnimalPayload:
    """Animal → HerriotAnimalPayload."""
    return HerriotAnimalPayload(
        animal_id=str(animal.id),
        inventory_number=animal.inventory_number,
        species_code=animal.species.code if animal.species_id else "",
        breed_code=getattr(animal.breed, "name", None) if animal.breed_id else None,
        sex=animal.sex,
        date_of_birth=animal.date_of_birth,
        name=animal.name or None,
        mother_uin=str(animal.mother_id) if animal.mother_id else None,
        father_uin=str(animal.father_id) if animal.father_id else None,
    )


def map_identifier_to_herriot(identifier) -> HerriotIdentifierPayload:
    """AnimalIdentifier → HerriotIdentifierPayload."""
    return HerriotIdentifierPayload(
        identifier_id=str(identifier.id),
        animal_id=str(identifier.animal_id),
        identifier_type=identifier.identifier_type,
        value=identifier.value,
        applied_at=identifier.applied_at,
        location_on_body=identifier.location_on_body or None,
    )


def map_weighing_to_herriot(weighing) -> HerriotWeighingPayload:
    """WeighingRecord → HerriotWeighingPayload."""
    return HerriotWeighingPayload(
        event_id=str(weighing.id),
        animal_id=str(weighing.animal_id),
        animal_inv=getattr(weighing.animal, "inventory_number", "") or "",
        weight_kg=weighing.weight,
        event_date=weighing.event_date,
    )


def map_transfer_to_herriot(transfer) -> HerriotTransferPayload:
    """TransferRecord → HerriotTransferPayload."""
    return HerriotTransferPayload(
        event_id=str(transfer.id),
        animal_id=str(transfer.animal_id),
        animal_inv=getattr(transfer.animal, "inventory_number", "") or "",
        from_group_id=str(transfer.from_group_id) if transfer.from_group_id else None,
        to_group_id=str(transfer.to_group_id),
        event_date=transfer.event_date,
    )


def map_culling_to_herriot(culling) -> HerriotCullingPayload:
    """CullingDecision → HerriotCullingPayload."""
    return HerriotCullingPayload(
        event_id=str(culling.id),
        animal_id=str(culling.animal_id),
        animal_inv=getattr(culling.animal, "inventory_number", "") or "",
        reason=culling.reason,
        event_date=culling.event_date,
    )


def map_vet_action_to_herriot(vet_action) -> HerriotVetEventPayload:
    """VeterinaryAction → HerriotVetEventPayload."""
    return HerriotVetEventPayload(
        event_id=str(vet_action.id),
        animal_id=str(vet_action.animal_id),
        animal_inv=getattr(vet_action.animal, "inventory_number", "") or "",
        action_type=vet_action.action_type,
        drug_id=str(vet_action.drug_id) if vet_action.drug_id else None,
        dose=vet_action.dose or None,
        event_date=vet_action.event_date,
    )
