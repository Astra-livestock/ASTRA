"""
абстракция адаптера государственной системы СНГ.

В РФ это уже реализовано через apps.integration (ВетИС.API SOAP, двухфазный
AMS-протокол). Здесь — общий интерфейс, чтобы добавление новой страны
требовало только реализации одного класса, а не дублирования Outbox/UI.

Принцип: реальная отправка в API стран КЗ/БР/УЗ/КГ невозможна без
официальных контрактов с гос-органами этих стран. Поэтому non-RU адаптеры
работают в file-export режиме: формируют CSV/JSON-файл, оператор вручную
загружает его в личный кабинет гос-системы. Когда появится API — заменяем
тело adapter.submit() без изменения вызывающего кода.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass(frozen=True)
class AdapterCapability:
    """Что умеет адаптер. Используется UI для скрытия недоступных операций."""

    can_register_animal: bool = False
    can_send_vet_event: bool = False
    can_send_identifier: bool = False
    can_register_transfer: bool = False
    can_register_culling: bool = False
    realtime_api: bool = False  # True = прямой SOAP/REST, False = file-export
    requires_manual_submission: bool = True


@dataclass(frozen=True)
class ExportPayload:
    """
    Универсальный контейнер для данных, отправляемых в гос-систему.

    headers: список колонок (для CSV) или поля JSON.
    rows: данные.
    metadata: служебная информация (период, число записей, идентификатор tenant).
    """

    headers: list[str]
    rows: list[list]
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class SubmitOutcome:
    """Результат submit() адаптера."""

    accepted: bool
    reference_id: str = ""
    message: str = ""
    raw_response: str = ""


class StateSystemAdapter(ABC):
    """
    Абстрактный адаптер гос-системы учёта животных.

    Реализации:
        RussiaAdapter        — обёртка над apps.integration HerriotAdapter (real API).
        KazakhstanAdapter    — file-export для ИСЖ (mock submit, генерация CSV).
        BelarusAdapter       — file-export для АИС-Прослеживаемость (CSV/XML).
        UzbekistanAdapter    — file-export для УзАгро (CSV).
        KyrgyzstanAdapter    — file-export для АгроКР (CSV).
    """

    country_code: str = "??"
    gov_system: str = "unknown"
    capabilities: AdapterCapability = AdapterCapability()

    # ---------------- Build payload ----------------
    @abstractmethod
    def build_animal_registry(self, *, tenant, period_from=None, period_to=None) -> ExportPayload:
        """Сформировать выгрузку реестра животных."""

    @abstractmethod
    def build_vet_events(self, *, tenant, period_from, period_to) -> ExportPayload:
        """Сформировать выгрузку ветеринарных событий."""

    # ---------------- Submit ----------------
    @abstractmethod
    def submit(self, payload: ExportPayload, *, job) -> SubmitOutcome:
        """
        Отправить выгрузку в гос-систему.

        Для адаптеров с realtime_api=False это no-op + установка статуса
        READY (оператор скачивает файл и загружает вручную).
        """


def with_primary_identifier(qs, *, animal_ref: str = "pk", types: tuple[str, ...] | None = None):
    """Добавить к выборке поле primary_identifier — значение основного активного
    идентификатора животного одним подзапросом, без запроса на каждую строку.

    Порядок выбора тот же, что у ``animal.identifiers.filter(...).first()``:
    сортировка модели AnimalIdentifier (основной, активный, новее), затем pk.
    """
    from django.db.models import OuterRef, Subquery

    from apps.core.models import AnimalIdentifier

    sub = AnimalIdentifier.objects.filter(animal=OuterRef(animal_ref), is_active=True)
    if types:
        sub = sub.filter(identifier_type__in=types)
    value = sub.order_by(*AnimalIdentifier._meta.ordering, "pk").values("value")[:1]
    return qs.annotate(primary_identifier=Subquery(value))
