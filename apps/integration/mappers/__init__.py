"""
Mapper-слой для внешних интеграций.

Принцип:
    [Django ORM event] → [mapper.to_payload()] → [Pydantic schema] → [dict for HTTP]

Это позволяет:
- валидировать payload ДО отправки во внешний API,
- ловить расхождения схемы локально (юнит-тесты на mapper),
- версионировать payload через явные классы (HerriotAnimalV2, ...),
- переиспользовать одну модель события для нескольких внешних систем.
"""
from .herriot import (
    HerriotAnimalPayload,
    HerriotCullingPayload,
    HerriotIdentifierPayload,
    HerriotTransferPayload,
    HerriotVetEventPayload,
    HerriotWeighingPayload,
    map_animal_to_herriot,
    map_culling_to_herriot,
    map_identifier_to_herriot,
    map_transfer_to_herriot,
    map_vet_action_to_herriot,
    map_weighing_to_herriot,
)

__all__ = [
    "HerriotAnimalPayload",
    "HerriotCullingPayload",
    "HerriotIdentifierPayload",
    "HerriotTransferPayload",
    "HerriotVetEventPayload",
    "HerriotWeighingPayload",
    "map_animal_to_herriot",
    "map_culling_to_herriot",
    "map_identifier_to_herriot",
    "map_transfer_to_herriot",
    "map_vet_action_to_herriot",
    "map_weighing_to_herriot",
]
