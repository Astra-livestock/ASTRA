"""
Контракт клиента ВетИС — единый интерфейс для mock/T2/prod реализаций.

Двухфазный протокол ApplicationManagementService:

    1. submit(operation_code, body_xml, local_transaction_id)
         → SubmitResult(application_id)

    2. poll(application_id)
         → PollResult(state, result_xml | errors)

Маппинг operation_code → service_id выполняется фабрикой/конфигом.
Тело конкретной операции (например, RegisterAnimalRequest) собирается
вышестоящим mapper-слоем.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass(frozen=True)
class SubmitResult:
    """Результат submitApplicationRequest."""

    application_id: str
    raw_response: str = ""


@dataclass(frozen=True)
class ChangeRecord:
    """
    Одна запись изменения, возвращённая GetXxxChangesList.

    Универсально покрывает animal / vet_event / identifier: каждая сущность
    в ВетИС имеет entity_guid + record_uuid; payload — произвольный dict
    с полями, специфичными для типа.
    """

    entity_guid: str
    record_uuid: str
    change_type: str  # CREATED|UPDATED|DELETED
    modified_at: str  # ISO-8601
    payload: dict


@dataclass(frozen=True)
class PollResult:
    """
    Результат receiveApplicationResultRequest.

    state ∈ {ACCEPTED, IN_PROCESS, COMPLETED, REJECTED}.
    Для COMPLETED — result_data_xml содержит payload (например, GUID/UUID
    зарегистрированной сущности).
    Для REJECTED — errors содержит причины отказа.
    """

    state: str
    is_terminal: bool = False
    result_data_xml: str = ""
    errors: list[str] = field(default_factory=list)
    raw_response: str = ""


class VetisClient(ABC):
    """
    Абстрактный клиент ВетИС.API.

    Реализации:
        SoapVetisClient — реальный SOAP по HTTPS (T2 / prod)
        MockVetisClient — in-process симулятор для тестов и dev
    """

    env: str = "abstract"

    @abstractmethod
    def submit(
        self,
        *,
        operation_code: str,
        body_xml: str,
        local_transaction_id: str,
    ) -> SubmitResult:
        """Отправить заявку, получить applicationId."""
        ...

    @abstractmethod
    def poll(self, application_id: str) -> PollResult:
        """Опросить результат заявки."""
        ...

    def get_changes(
        self,
        *,
        entity_type: str,
        since,
        until,
    ) -> list[ChangeRecord]:
        """
        Reconciliation: pull-обращение GetXxxChangesList.

        По умолчанию пустой список — реальные клиенты переопределяют.
        entity_type ∈ {animal, vet_event, identifier}.
        """
        return []

    def healthcheck(self) -> bool:
        """
        Лёгкая проверка доступности эндпоинта (для health-дашборда).
        По умолчанию True; реальные клиенты переопределяют.
        """
        return True
