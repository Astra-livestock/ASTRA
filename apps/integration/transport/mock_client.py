"""
In-process симулятор T2-контура ВетИС.

Назначение:
    1. Разработка ДО получения боевого доступа в T2 — UI/Celery-flow можно
       прогонять и демонстрировать без интернета и реальных кредов.
    2. Юнит-тесты state-machine и мапперов — детерминированный, без сети.
    3. Демо коммерческим заказчикам — клик "включить интеграцию", и
       outbox-пайплайн "оживает", визуально неотличимо от боевого.

Семантика:
    submit()  — генерирует applicationId, кладёт заявку во внутренний
                словарь со временем создания и "сценарием" обработки.
    poll()    — по часам реального времени возвращает ACCEPTED →
                IN_PROCESS → COMPLETED|REJECTED.

Сценарии обработки переключаются через env / Django setting:
    VETIS_MOCK_SCENARIO = "happy"   — всё успешно за ~5 секунд (по умолчанию)
    VETIS_MOCK_SCENARIO = "slow"    — 30 секунд до COMPLETED (для UI-тестов)
    VETIS_MOCK_SCENARIO = "reject"  — REJECTED с описательной ошибкой
    VETIS_MOCK_SCENARIO = "fault"   — SOAP Fault при submit (auth-ошибка)

В тестах сценарий можно переопределить точечно через monkeypatch на класс.
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field

import structlog
from django.utils.translation import gettext

from .base import ChangeRecord, PollResult, SubmitResult, VetisClient
from .exceptions import VetisAuthError, VetisValidationError

logger = structlog.get_logger(__name__)

# Заявки дублируются в Django cache (Redis), чтобы submit и poll работали
# из разных процессов Celery (prefork, -c N) и разных контейнеров.
_CACHE_PREFIX = "vetis_mock:"
_CACHE_TTL = 24 * 3600


def _warn_cache_down(exc):
    """M10: при сбое Redis mock работает в памяти процесса — при -c N это ломает poll."""
    logger.warning("mock_vetis_cache_unavailable", error=str(exc),
                   hint=gettext("заявки видны только этому процессу Celery"))


def _cache_get(key):
    try:
        from django.core.cache import cache
        return cache.get(_CACHE_PREFIX + key)
    except Exception as exc:  # Redis недоступен — работаем только с памятью процесса
        _warn_cache_down(exc)
        return None


def _cache_set(key, value) -> bool:
    try:
        from django.core.cache import cache
        cache.set(_CACHE_PREFIX + key, value, _CACHE_TTL)
        return True
    except Exception as exc:
        _warn_cache_down(exc)
        return False


def _cache_delete_many(keys) -> None:
    try:
        from django.core.cache import cache
        cache.delete_many([_CACHE_PREFIX + k for k in keys])
    except Exception as exc:
        _warn_cache_down(exc)


@dataclass
class _MockApplication:
    application_id: str
    operation_code: str
    body_xml: str
    local_transaction_id: str
    created_at: float
    scenario: str = "happy"
    poll_count: int = 0
    result_data_xml: str = ""
    errors: list[str] = field(default_factory=list)


class MockVetisClient(VetisClient):
    """
    Симулятор T2. Хранит заявки в памяти процесса и дублирует их в Django
    cache, поэтому корректно работает при нескольких процессах Celery.
    Для prod используется SoapVetisClient.
    """

    env = "mock"

    # Класс-уровневое состояние, чтобы submit/poll переживали реинициализацию
    # клиента в рамках одного процесса (Celery worker).
    _store: dict[str, _MockApplication] = {}
    _lock = threading.Lock()
    # Ключи, записанные этим процессом в cache, — чтобы reset() их удалил.
    _cache_keys: set[str] = set()

    # Reconciliation: инъекция фейковых изменений от mock "удалённой" стороны.
    # Ключ — entity_type ("animal"|"vet_event"|"identifier"), значение — список
    # ChangeRecord. Тесты заполняют это через inject_change().
    _changes: dict[str, list[ChangeRecord]] = {}

    # Сколько секунд "обработка" в happy-сценарии
    HAPPY_DELAY_SEC = 2.0
    SLOW_DELAY_SEC = 30.0
    # Источник времени: тесты подменяют его, а не ждут через sleep (T-M7)
    clock = staticmethod(time.time)

    def __init__(self, *, scenario: str = "happy"):
        self.default_scenario = scenario

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def submit(
        self,
        *,
        operation_code: str,
        body_xml: str,
        local_transaction_id: str,
    ) -> SubmitResult:
        scenario = self._scenario_for_operation(operation_code, body_xml)

        if scenario == "fault":
            logger.info(
                "mock_vetis_submit_rejected_at_auth",
                operation=operation_code,
                local_transaction_id=local_transaction_id,
            )
            raise VetisAuthError(
                "Mock: invalid apiKey/issuerId combination",
                fault_code="AUTH_FAILED",
                fault_string="Mock fault for testing",
            )

        if scenario == "validate":
            raise VetisValidationError(
                "Mock: payload XSD validation failed",
                fault_code="400",
                fault_string="Mock validation error",
            )

        # Дедупликация по localTransactionId — как в реальном AMS
        with self._lock:
            existing = self._find_by_transaction(local_transaction_id)
            if existing is not None:
                logger.info(
                    "mock_vetis_submit_dedup",
                    application_id=existing.application_id,
                    local_transaction_id=local_transaction_id,
                )
                return SubmitResult(application_id=existing.application_id, raw_response="<mock/>")

            app_id = str(uuid.uuid4())
            self._store[app_id] = _MockApplication(
                application_id=app_id,
                operation_code=operation_code,
                body_xml=body_xml,
                local_transaction_id=local_transaction_id,
                created_at=self.clock(),
                scenario=scenario,
            )
            self._persist(self._store[app_id])

        logger.info(
            "mock_vetis_submit_accepted",
            application_id=app_id,
            operation=operation_code,
            scenario=scenario,
        )
        return SubmitResult(application_id=app_id, raw_response="<mock submit/>")

    def poll(self, application_id: str) -> PollResult:
        with self._lock:
            app = self._store.get(application_id)
        if app is None:
            app = _cache_get(f"app:{application_id}")
            if app is not None:
                with self._lock:
                    self._store[application_id] = app
        if app is None:
            # Симулируем "результат не найден" — ВетИС возвращает Fault
            return PollResult(
                state="REJECTED",
                is_terminal=True,
                errors=[f"Mock: application {application_id} not found"],
                raw_response="<mock not_found/>",
            )

        app.poll_count += 1
        elapsed = self.clock() - app.created_at
        delay = self.SLOW_DELAY_SEC if app.scenario == "slow" else self.HAPPY_DELAY_SEC

        # Первый poll быстрее delay → ACCEPTED
        if elapsed < delay * 0.3:
            return PollResult(state="ACCEPTED", is_terminal=False, raw_response="<mock accepted/>")

        # Середина — IN_PROCESS
        if elapsed < delay:
            return PollResult(state="IN_PROCESS", is_terminal=False, raw_response="<mock in_process/>")

        # Терминальное состояние
        if app.scenario == "reject":
            errors = [gettext("Mock: животное с таким УНСМ уже зарегистрировано")]
            return PollResult(
                state="REJECTED",
                is_terminal=True,
                errors=errors,
                raw_response="<mock rejected/>",
            )

        # COMPLETED — синтезируем GUID/UUID для регистрационных операций
        if app.operation_code.endswith("RegisterAnimal"):
            generated_guid = str(uuid.uuid4())
            generated_uuid = str(uuid.uuid4())
            result_xml = (
                f'<animal>'
                f'<guid>{generated_guid}</guid>'
                f'<uuid>{generated_uuid}</uuid>'
                f'<status>REGISTERED</status>'
                f'</animal>'
            )
        elif app.operation_code.endswith("RegisterAnimalIdentificationMeans"):
            generated_guid = str(uuid.uuid4())
            result_xml = (
                f'<identifier>'
                f'<guid>{generated_guid}</guid>'
                f'<status>APPLIED</status>'
                f'</identifier>'
            )
        elif app.operation_code.endswith("RegisterAnimalVeterinaryEvent"):
            generated_guid = str(uuid.uuid4())
            result_xml = (
                f'<vetEvent>'
                f'<guid>{generated_guid}</guid>'
                f'<status>RECORDED</status>'
                f'</vetEvent>'
            )
        else:
            result_xml = (
                f'<result><guid>{uuid.uuid4()}</guid><status>OK</status></result>'
            )

        app.result_data_xml = result_xml
        return PollResult(
            state="COMPLETED",
            is_terminal=True,
            result_data_xml=result_xml,
            raw_response="<mock completed/>",
        )

    def get_changes(
        self,
        *,
        entity_type: str,
        since,
        until,
    ) -> list[ChangeRecord]:
        """
        Симуляция GetXxxChangesList: возвращает предварительно инъецированные
        изменения в окне [since, until]. Если времени нет — фильтр не
        применяется (для простоты демонстрации).
        """
        with self._lock:
            candidates = list(self._changes.get(entity_type, []))

        if since is None and until is None:
            return candidates

        def _in_window(record: ChangeRecord) -> bool:
            from datetime import datetime
            try:
                ts = datetime.fromisoformat(record.modified_at.replace("Z", "+00:00"))
            except ValueError:
                return True
            if since and ts < since:
                return False
            if until and ts > until:
                return False
            return True

        return [c for c in candidates if _in_window(c)]

    def healthcheck(self) -> bool:
        return True

    # ------------------------------------------------------------------
    # Test helpers
    # ------------------------------------------------------------------

    @classmethod
    def inject_change(cls, entity_type: str, record: ChangeRecord) -> None:
        """Добавить фейковое изменение, которое вернёт get_changes."""
        with cls._lock:
            cls._changes.setdefault(entity_type, []).append(record)

    @classmethod
    def reset(cls):
        """Очистить in-memory store. Используется в setUp/tearDown тестов."""
        with cls._lock:
            cls._store.clear()
            cls._changes.clear()
            _cache_delete_many(cls._cache_keys)
            cls._cache_keys.clear()

    @classmethod
    def submitted_applications(cls) -> list[_MockApplication]:
        """Снимок всех зарегистрированных заявок (для assertions)."""
        with cls._lock:
            return list(cls._store.values())

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _scenario_for_operation(self, operation_code: str, body_xml: str) -> str:
        """
        Можно зашить особый сценарий по operation_code или маркеру в body_xml.
        Это позволяет в demo-/UI-тестах класть в payload {"_mock_scenario": "reject"}.
        """
        if "<scenario_reject/>" in body_xml:
            return "reject"
        if "<scenario_validate/>" in body_xml:
            return "validate"
        if "<scenario_fault/>" in body_xml:
            return "fault"
        if "<scenario_slow/>" in body_xml:
            return "slow"
        return self.default_scenario

    def _find_by_transaction(self, local_transaction_id: str) -> _MockApplication | None:
        for app in self._store.values():
            if app.local_transaction_id == local_transaction_id:
                return app
        app_id = _cache_get(f"ltx:{local_transaction_id}")
        if app_id:
            return _cache_get(f"app:{app_id}")
        return None

    @classmethod
    def _persist(cls, app: _MockApplication) -> None:
        for key, value in (
            (f"app:{app.application_id}", app),
            (f"ltx:{app.local_transaction_id}", app.application_id),
        ):
            if _cache_set(key, value):
                cls._cache_keys.add(key)
