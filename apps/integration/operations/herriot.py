"""
Спецификации операций Хорриот.

Каждая операция = OperationSpec с builder (payload→XML) и on_complete-handler.
Builders создают XML-фрагмент, который вкладывается в <apldef:application/data>
в submitApplicationRequest (см. transport.envelope.build_submit_envelope).

Namespaces используем те же, что Хорриот WSDL v1.0b-20250203:
    hrt   = http://api.vetrf.ru/schema/cdm/herriot/v2
    base  = http://api.vetrf.ru/schema/cdm/base
    dt    = http://api.vetrf.ru/schema/cdm/dictionary/v2

Полный XSD-комплаенс будет проверен на T2; на этапе mock — XML строится
под структуру, которую парсит наш MockVetisClient.
"""
from __future__ import annotations

from xml.sax.saxutils import escape, quoteattr

from apps.integration.models import VetisDictionaryEntry

from .base import OperationSpec, register_operation

HRT_NS = "http://api.vetrf.ru/schema/cdm/herriot/application/v2"
BASE_NS = "http://api.vetrf.ru/schema/cdm/base"
DT_NS = "http://api.vetrf.ru/schema/cdm/dictionary/v2"


# ---------------------------------------------------------------------------
# Низкоуровневые helpers
# ---------------------------------------------------------------------------


def _opt(tag: str, value, *, ns_prefix: str = "hrt") -> str:
    """Вставить опциональный элемент только если value истинен."""
    if value is None or value == "":
        return ""
    return f"<{ns_prefix}:{tag}>{escape(str(value))}</{ns_prefix}:{tag}>"


def _req(tag: str, value, *, ns_prefix: str = "hrt") -> str:
    """Обязательный элемент. ValueError если value пуст."""
    if value is None or value == "":
        raise ValueError(f"Обязательное поле {tag!r} пусто")
    return f"<{ns_prefix}:{tag}>{escape(str(value))}</{ns_prefix}:{tag}>"


def _resolve_dict(dict_name: str, code: str, *, strict: bool = True) -> str | None:
    """
    Найти GUID записи справочника по локальному коду.

    Порядок поиска в кэше VetisDictionaryEntry:
        1. точное совпадение кода (sheep → sp-sheep-guid);
        2. совпадение по названию без учёта регистра — порода хранится
           локально как название («Романовская»), а не как мнемокод;
        3. базовый код до «_» — локальные подвиды видов (cattle_dairy,
           cattle_beef) соответствуют одной записи Цербера (cattle).

    Справочник ещё не загружен (кэш пуст):
      * VETIS_ENV=mock (dev/CI) — None, событие отправляется в симулятор;
      * t2/prod — DictionaryNotReadyError (временная ошибка → повтор), чтобы
        в реальный ВетИС не ушли локальные коды вместо GUID.
    Кэш заполнен, но код не найден: strict=True → ValueError
    (→ DEAD_LETTER), strict=False → None (для необязательных полей).
    """
    if not code:
        return None
    from apps.integration.dictionaries import resolve_guid
    guid = resolve_guid(dict_name, code)
    if guid:
        return guid

    active = VetisDictionaryEntry.objects.filter(dict_name=dict_name, is_active=True)
    by_name = active.filter(name__iexact=code).first()
    if by_name:
        return by_name.guid
    if "_" in code:
        base = resolve_guid(dict_name, code.split("_", 1)[0])
        if base:
            return base

    from django.conf import settings

    from .base import DictionaryNotReadyError

    if not active.exists():
        if strict and getattr(settings, "VETIS_ENV", "mock") != "mock":
            raise DictionaryNotReadyError(
                f"Справочник {dict_name!r} не загружен. Выполните "
                f"python manage.py refresh_vetis_dictionaries.",
            )
        return None
    if strict:
        raise ValueError(
            f"Код {code!r} не найден в активном справочнике {dict_name!r}. "
            f"Обновите справочники: python manage.py refresh_vetis_dictionaries."
        )
    return None


def _root(operation: str, inner: str) -> str:
    """Обёртка корневого элемента запроса с namespace-декларациями."""
    return (
        f'<hrt:{operation} '
        f'xmlns:hrt={quoteattr(HRT_NS)} '
        f'xmlns:base={quoteattr(BASE_NS)} '
        f'xmlns:dt={quoteattr(DT_NS)}>'
        f'{inner}'
        f'</hrt:{operation}>'
    )


# ---------------------------------------------------------------------------
# AMS.HRT.1 — карточка животного
# ---------------------------------------------------------------------------


def _build_register_animal(payload: dict) -> str:
    """
    Сборка RegisterAnimalRequest.

    Минимальный набор обязательных полей для индивидуального животного:
        animal_id (локальный) → передаётся в localId
        species_guid          → вид из справочника Цербера
        breed_guid            → порода (опц.)
        sex                   → male|female
        date_of_birth         → ISO YYYY-MM-DD
        keeping_purpose       → код назначения (для МРС/КРС)
        identification        → УНСМ/RFID и место крепления
    """
    species = (
        payload.get("species_guid")
        or _resolve_dict(VetisDictionaryEntry.DictName.SPECIES, payload.get("species_code", ""))
        or payload.get("species_code")
    )
    breed = (
        payload.get("breed_guid")
        or _resolve_dict(VetisDictionaryEntry.DictName.BREED, payload.get("breed_code", ""), strict=False)
        or payload.get("breed_code")
    )
    inner = (
        _req("localId", payload.get("animal_id"))
        + _req("species", species)
        + _opt("breed", breed)
        + _req("sex", payload.get("sex"))
        + _req("birthDate", payload.get("date_of_birth"))
        + _opt("name", payload.get("name"))
        + _opt("motherUin", payload.get("mother_uin"))
        + _opt("fatherUin", payload.get("father_uin"))
        + _opt("keepingPurpose", payload.get("keeping_purpose"))
    )
    return _root("RegisterAnimalRequest", inner)


def _on_animal_registered(event, poll_result) -> None:
    """
    После COMPLETED для RegisterAnimal — сохранить GUID/UUID в VetisEntityRef.

    Парсим simplified XML из MockVetisClient или реального ответа Хорриот:
        <animal><guid>...</guid><uuid>...</uuid></animal>
    """
    from lxml import etree

    from apps.integration.models import VetisEntityRef

    if not poll_result.result_data_xml:
        return
    try:
        node = etree.fromstring(poll_result.result_data_xml.encode("utf-8"))
    except Exception:
        return

    guid_nodes = node.xpath("//*[local-name()='guid']")
    uuid_nodes = node.xpath("//*[local-name()='uuid']")
    if not guid_nodes or not guid_nodes[0].text:
        return

    entity_guid = guid_nodes[0].text.strip()
    record_uuid = uuid_nodes[0].text.strip() if uuid_nodes and uuid_nodes[0].text else ""

    animal_id = event.payload.get("animal_id") or str(event.entity_id or "")
    if not animal_id:
        return

    VetisEntityRef.objects.update_or_create(
        service=VetisEntityRef.Service.HERRIOT,
        local_entity_type="animal",
        local_entity_id=animal_id,
        defaults={
            "entity_guid": entity_guid,
            "record_uuid": record_uuid,
            "tenant": event.tenant,
        },
    )


register_operation(OperationSpec(
    event_type="animal.created",
    operation_code="AMS.HRT.1.RegisterAnimal",
    service="herriot",
    builder=_build_register_animal,
    on_complete=_on_animal_registered,
))


# --- ModifyAnimalRegistration ---

def _build_modify_animal(payload: dict) -> str:
    inner = (
        _req("localId", payload.get("animal_id"))
        + _opt("recordUuid", payload.get("record_uuid"))
        + _opt("name", payload.get("name"))
        + _opt("keepingPurpose", payload.get("keeping_purpose"))
    )
    return _root("ModifyAnimalRegistrationRequest", inner)


register_operation(OperationSpec(
    event_type="animal.updated",
    operation_code="AMS.HRT.1.ModifyAnimalRegistration",
    service="herriot",
    builder=_build_modify_animal,
    on_complete=_on_animal_registered,  # обновляет record_uuid
))


# ---------------------------------------------------------------------------
# AMS.HRT.2 — средства маркирования
# ---------------------------------------------------------------------------


def _build_register_identifier(payload: dict) -> str:
    inner = (
        _req("animalLocalId", payload.get("animal_id"))
        + _req("identifierType", payload.get("identifier_type"))
        + _req("value", payload.get("value"))
        + _req("appliedAt", payload.get("applied_at"))
        + _opt("locationOnBody", payload.get("location_on_body"))
    )
    return _root("RegisterAnimalIdentificationMeansRequest", inner)


def _on_identifier_registered(event, poll_result) -> None:
    from lxml import etree

    from apps.integration.models import VetisEntityRef

    if not poll_result.result_data_xml:
        return
    try:
        node = etree.fromstring(poll_result.result_data_xml.encode("utf-8"))
    except Exception:
        return
    guid_nodes = node.xpath("//*[local-name()='guid']")
    if not guid_nodes or not guid_nodes[0].text:
        return

    identifier_id = event.payload.get("identifier_id") or str(event.entity_id or "")
    if not identifier_id:
        return
    VetisEntityRef.objects.update_or_create(
        service=VetisEntityRef.Service.HERRIOT,
        local_entity_type="identifier",
        local_entity_id=identifier_id,
        defaults={
            "entity_guid": guid_nodes[0].text.strip(),
            "tenant": event.tenant,
            "external_number": event.payload.get("value", ""),
        },
    )


register_operation(OperationSpec(
    event_type="identifier.created",
    operation_code="AMS.HRT.2.RegisterAnimalIdentificationMeans",
    service="herriot",
    builder=_build_register_identifier,
    on_complete=_on_identifier_registered,
))


# ---------------------------------------------------------------------------
# AMS.HRT.3 — ветеринарные события
# ---------------------------------------------------------------------------


def _build_register_vet_event(payload: dict) -> str:
    inner = (
        _req("animalLocalId", payload.get("animal_id"))
        + _req("eventType", payload.get("action_type"))
        + _req("eventDate", payload.get("event_date"))
        + _opt("description", payload.get("description"))
        + _opt("drugCode", payload.get("drug_code") or payload.get("drug_id"))
        # маппер HerriotVetEventPayload кладёт дозу в "dose"
        + _opt("dosage", payload.get("dosage") or payload.get("dose"))
        + _opt("vetSpecialist", payload.get("vet_specialist"))
    )
    return _root("RegisterAnimalVeterinaryEventRequest", inner)


def _on_vet_event_registered(event, poll_result) -> None:
    from lxml import etree

    from apps.integration.models import VetisEntityRef

    if not poll_result.result_data_xml:
        return
    try:
        node = etree.fromstring(poll_result.result_data_xml.encode("utf-8"))
    except Exception:
        return
    guid_nodes = node.xpath("//*[local-name()='guid']")
    if not guid_nodes or not guid_nodes[0].text:
        return

    vet_event_id = (
        event.payload.get("vet_event_id")
        or event.payload.get("event_id")  # ключ из HerriotVetEventPayload
        or str(event.entity_id or "")
    )
    if not vet_event_id:
        return
    VetisEntityRef.objects.update_or_create(
        service=VetisEntityRef.Service.HERRIOT,
        local_entity_type="vet_event",
        local_entity_id=vet_event_id,
        defaults={
            "entity_guid": guid_nodes[0].text.strip(),
            "tenant": event.tenant,
        },
    )


register_operation(OperationSpec(
    event_type="vet_action.created",
    operation_code="AMS.HRT.3.RegisterAnimalVeterinaryEvent",
    service="herriot",
    builder=_build_register_vet_event,
    on_complete=_on_vet_event_registered,
))


# ---------------------------------------------------------------------------
# AMS.HRT.1 — перемещения
# ---------------------------------------------------------------------------


def _build_register_movement(payload: dict) -> str:
    inner = (
        _req("animalLocalId", payload.get("animal_id"))
        + _req("eventDate", payload.get("event_date"))
        + _opt("fromGroupGuid", payload.get("from_group_guid"))
        + _opt("toGroupGuid", payload.get("to_group_guid") or payload.get("to_group_id"))
        + _opt("reason", payload.get("reason"))
    )
    return _root("RegisterAnimalMovementEventRequest", inner)


register_operation(OperationSpec(
    event_type="transfer.created",
    operation_code="AMS.HRT.1.RegisterAnimalMovementEvent",
    service="herriot",
    builder=_build_register_movement,
))


# ---------------------------------------------------------------------------
# AMS.HRT.1 — выбытие/убой
# ---------------------------------------------------------------------------


def _build_terminate_registration(payload: dict) -> str:
    inner = (
        _req("animalLocalId", payload.get("animal_id"))
        + _req("eventDate", payload.get("event_date"))
        + _req("reason", payload.get("reason"))
        + _opt("description", payload.get("description"))
    )
    return _root("TerminateAnimalRegistrationRequest", inner)


register_operation(OperationSpec(
    event_type="culling.created",
    operation_code="AMS.HRT.1.TerminateAnimalRegistration",
    service="herriot",
    builder=_build_terminate_registration,
))


# ---------------------------------------------------------------------------
# AMS.HRT.3 — взвешивания (как ветеринарное событие со специальным типом)
# ---------------------------------------------------------------------------


def _build_register_weighing(payload: dict) -> str:
    unit_code = payload.get("unit") or "kg"
    unit = (
        payload.get("unit_guid")
        or _resolve_dict(VetisDictionaryEntry.DictName.UNIT, unit_code)
        or unit_code
    )
    inner = (
        _req("animalLocalId", payload.get("animal_id"))
        + _req("eventDate", payload.get("event_date"))
        + '<hrt:eventType>weighing</hrt:eventType>'
        # HerriotWeighingPayload кладёт вес в "weight_kg"; "weight" — legacy-ключ.
        + _req("weight", payload.get("weight_kg") or payload.get("weight"))
        + _opt("unit", unit)
    )
    return _root("RegisterAnimalVeterinaryEventRequest", inner)


register_operation(OperationSpec(
    event_type="weighing.created",
    operation_code="AMS.HRT.3.RegisterAnimalVeterinaryEvent",
    service="herriot",
    builder=_build_register_weighing,
))
