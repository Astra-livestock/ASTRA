"""
Кэш справочников Цербера и валидация кодов.

Точки входа:
    - `refresh_dictionary(dict_name)` — синхронная загрузка одного справочника.
    - `refresh_all_dictionaries()` — полная переборка (вызывается beat-задачей и
      management-командой `refresh_vetis_dictionaries`).
    - `validate_code(dict_name, code)` → `VetisDictionaryEntry | None` — вызывается
      мапперами перед сборкой SOAP-payload.
"""
from .service import (
    DictionaryServiceClient,
    MockDictionaryServiceClient,
    get_dictionary_client,
    refresh_all_dictionaries,
    refresh_dictionary,
    resolve_guid,
    validate_code,
)

__all__ = [
    "DictionaryServiceClient",
    "MockDictionaryServiceClient",
    "get_dictionary_client",
    "refresh_all_dictionaries",
    "refresh_dictionary",
    "resolve_guid",
    "validate_code",
]
