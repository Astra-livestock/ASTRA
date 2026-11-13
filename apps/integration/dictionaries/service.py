"""
Сервис-клиент справочников Цербера (EnterpriseService + DictionaryService) с кэшем.

Архитектура:
    - `DictionaryServiceClient` — абстрактный контракт (SOAP).
    - `SoapDictionaryClient` — реальный клиент (T2/prod).
    - `MockDictionaryServiceClient` — in-process симулятор для dev/тестов;
      возвращает реалистичный набор видов/пород/болезней.
    - `refresh_dictionary(dict_name)` — upsert записей в VetisDictionaryEntry.
    - `validate_code(dict_name, code)` / `resolve_guid(dict_name, code)` —
      lookup из кэша для мапперов.

Справочники подгружаются целиком (полная перезагрузка), а не инкрементально:
объём компактный (< 10 тыс записей), а простота критична для поддержки.
"""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass

import structlog
from django.conf import settings
from django.db import transaction
from django.utils.translation import gettext

from apps.integration.models import VetisDictionaryEntry

logger = structlog.get_logger(__name__)


@dataclass
class DictionaryEntry:
    """DTO — одна запись справочника, как её вернул ВетИС."""

    dict_name: str
    guid: str
    code: str
    name: str
    parent_guid: str = ""
    data: dict | None = None
    is_active: bool = True


# ---------------------------------------------------------------------------
# Client contract
# ---------------------------------------------------------------------------


class DictionaryServiceClient(ABC):
    """Контракт клиента справочников."""

    @abstractmethod
    def fetch(self, dict_name: str) -> Iterable[DictionaryEntry]:
        """Вернуть все записи справочника `dict_name`."""


# ---------------------------------------------------------------------------
# Mock (dev / tests)
# ---------------------------------------------------------------------------


_MOCK_DATA: dict[str, list[DictionaryEntry]] = {
    VetisDictionaryEntry.DictName.SPECIES: [
        DictionaryEntry("species", "sp-cattle-guid", "cattle", "КРС"),
        DictionaryEntry("species", "sp-sheep-guid", "sheep", "Мелкий рогатый скот"),
        DictionaryEntry("species", "sp-pig-guid", "pig", "Свиньи"),
        DictionaryEntry("species", "sp-horse-guid", "horse", "Лошади"),
    ],
    VetisDictionaryEntry.DictName.BREED: [
        DictionaryEntry("breed", "br-hol-guid", "holstein", "Голштинская", parent_guid="sp-cattle-guid"),
        DictionaryEntry("breed", "br-rom-guid", "romanovskaya", "Романовская", parent_guid="sp-sheep-guid"),
    ],
    VetisDictionaryEntry.DictName.DISEASE: [
        DictionaryEntry("disease", "ds-mastitis-guid", "mastitis", "Мастит"),
        DictionaryEntry("disease", "ds-brucellosis-guid", "brucellosis", "Бруцеллёз"),
    ],
    VetisDictionaryEntry.DictName.DRUG: [
        DictionaryEntry("drug", "dr-pen-guid", "penicillin", "Пенициллин"),
        DictionaryEntry("drug", "dr-ivm-guid", "ivermectin", "Ивермектин"),
    ],
    VetisDictionaryEntry.DictName.UNIT: [
        DictionaryEntry("unit", "u-kg-guid", "kg", "Килограмм"),
        DictionaryEntry("unit", "u-piece-guid", "piece", "Штука"),
        DictionaryEntry("unit", "u-ml-guid", "ml", "Миллилитр"),
    ],
    VetisDictionaryEntry.DictName.EVENT_TYPE: [
        DictionaryEntry("event_type", "ev-weigh-guid", "weighing", "Взвешивание"),
        DictionaryEntry("event_type", "ev-treat-guid", "treatment", "Лечение"),
        DictionaryEntry("event_type", "ev-vacc-guid", "vaccination", "Вакцинация"),
    ],
    VetisDictionaryEntry.DictName.IDENTIFIER_TYPE: [
        DictionaryEntry("identifier_type", "id-tag-guid", "ear_tag", "Ушная бирка"),
        DictionaryEntry("identifier_type", "id-rfid-guid", "rfid", "RFID-чип"),
        DictionaryEntry("identifier_type", "id-brand-guid", "brand", "Тавро"),
    ],
    VetisDictionaryEntry.DictName.REGION: [
        DictionaryEntry("region", "reg-moscow-guid", "77", "Москва", data={"okato": "45000000000"}),
        DictionaryEntry("region", "reg-moobl-guid", "50", "Московская область", data={"okato": "46000000000"}),
    ],
    VetisDictionaryEntry.DictName.ENTERPRISE_TYPE: [
        DictionaryEntry("enterprise_type", "ent-farm-guid", "farm", "Животноводческое хозяйство"),
        DictionaryEntry("enterprise_type", "ent-slaught-guid", "slaughterhouse", "Убойный пункт"),
    ],
}


class MockDictionaryServiceClient(DictionaryServiceClient):
    """In-process симулятор справочников для dev и тестов."""

    env = "mock"

    def fetch(self, dict_name: str) -> Iterable[DictionaryEntry]:
        return list(_MOCK_DATA.get(dict_name, []))


# ---------------------------------------------------------------------------
# SOAP client (T2 / prod)
# ---------------------------------------------------------------------------


class SoapDictionaryClient(DictionaryServiceClient):
    """
    Реальный клиент Цербер.API (DictionaryService + EnterpriseService).

    Пока заглушка: полная реализация требует уточнений по версии WSDL при
    получении доступа к T2. Метод `fetch` бросает NotImplementedError —
    в production-окружении надо явно запустить refresh на реальной среде,
    чтобы отладить маппинг responses. Для unit-тестов и диплом-защиты
    используется MockDictionaryServiceClient, который возвращает те же
    DTO-объекты, что и будущий SOAP-клиент.
    """

    env = "soap"

    def __init__(self, *, base_url: str, username: str, password: str, api_key: str):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.api_key = api_key

    def fetch(self, dict_name: str) -> Iterable[DictionaryEntry]:
        raise NotImplementedError(
            gettext("SoapDictionaryClient.fetch будет реализован после получения доступа "
            "к T2 (требует отладки реальных ответов Цербера). Сейчас в dev-режиме "
            "используйте VETIS_ENV=mock.")
        )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def get_dictionary_client() -> DictionaryServiceClient:
    """
    Возвращает клиент в зависимости от VETIS_ENV.

    mock → MockDictionaryServiceClient (dev, CI).
    t2/prod → SoapDictionaryClient.
    """
    env = getattr(settings, "VETIS_ENV", "mock")
    if env == "mock":
        return MockDictionaryServiceClient()
    return SoapDictionaryClient(
        base_url=getattr(settings, "VETIS_BASE_URL", ""),
        username=getattr(settings, "VETIS_USERNAME", ""),
        password=getattr(settings, "VETIS_PASSWORD", ""),
        api_key=getattr(settings, "VETIS_API_KEY", ""),
    )


# ---------------------------------------------------------------------------
# Refresh (upsert)
# ---------------------------------------------------------------------------


@dataclass
class RefreshResult:
    dict_name: str
    fetched: int
    created: int
    updated: int
    deactivated: int
    duration_ms: int


def refresh_dictionary(
    dict_name: str,
    *,
    client: DictionaryServiceClient | None = None,
) -> RefreshResult:
    """
    Полная синхронизация одного справочника.

    Отсутствующие в новом срезе записи помечаются `is_active=False`
    (soft-delete) — старые GUID могут встречаться в исторических данных.
    """
    if client is None:
        client = get_dictionary_client()

    started = time.monotonic()
    entries = list(client.fetch(dict_name))
    fetched_guids = {e.guid for e in entries}

    created = updated = 0
    with transaction.atomic():
        for entry in entries:
            obj, is_created = VetisDictionaryEntry.objects.update_or_create(
                dict_name=entry.dict_name,
                guid=entry.guid,
                defaults={
                    "code": entry.code,
                    "name": entry.name,
                    "parent_guid": entry.parent_guid,
                    "data": entry.data or {},
                    "is_active": entry.is_active,
                },
            )
            if is_created:
                created += 1
            else:
                updated += 1

        deactivated = VetisDictionaryEntry.objects.filter(
            dict_name=dict_name, is_active=True,
        ).exclude(guid__in=fetched_guids).update(is_active=False)

    duration_ms = int((time.monotonic() - started) * 1000)
    logger.info(
        "vetis_dict_refreshed",
        dict_name=dict_name,
        fetched=len(entries),
        created=created,
        updated=updated,
        deactivated=deactivated,
        duration_ms=duration_ms,
    )
    return RefreshResult(
        dict_name=dict_name,
        fetched=len(entries),
        created=created,
        updated=updated,
        deactivated=deactivated,
        duration_ms=duration_ms,
    )


def refresh_all_dictionaries(
    *,
    client: DictionaryServiceClient | None = None,
) -> list[RefreshResult]:
    """Обновить все справочники из DictName.choices."""
    if client is None:
        client = get_dictionary_client()
    results = []
    for value, _label in VetisDictionaryEntry.DictName.choices:
        try:
            results.append(refresh_dictionary(value, client=client))
        except NotImplementedError:
            logger.warning("vetis_dict_skipped_unimplemented", dict_name=value)
        except Exception as exc:
            logger.error(
                "vetis_dict_refresh_failed",
                dict_name=value, error=str(exc), exc_info=True,
            )
    return results


# ---------------------------------------------------------------------------
# Lookup helpers (used by mappers)
# ---------------------------------------------------------------------------


def validate_code(dict_name: str, code: str) -> VetisDictionaryEntry | None:
    """
    Проверить, что `code` присутствует в активном кэше справочника.

    Возвращает запись или None. Мапперы используют результат для ранней
    валидации перед сборкой SOAP-payload: неактуальный код → DEAD_LETTER,
    а не мусорный REJECTED от ВетИС через 3 дня.
    """
    if not code:
        return None
    return (
        VetisDictionaryEntry.objects
        .filter(dict_name=dict_name, code=code, is_active=True)
        .first()
    )


def resolve_guid(dict_name: str, code: str) -> str | None:
    """Вернуть GUID активной записи справочника по локальному коду."""
    entry = validate_code(dict_name, code)
    return entry.guid if entry else None
