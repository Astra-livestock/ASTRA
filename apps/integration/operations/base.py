"""
Реестр и контракт операций ВетИС.

OperationSpec связывает локальный event_type с:
    - operation_code (для логов и SERVICE_ID_BY_OPERATION в transport)
    - builder        (превращает Pydantic-payload в SOAP body XML)
    - on_complete    (callback после COMPLETED — сохраняет guid/uuid в VetisEntityRef)
    - service        (Service.HERRIOT/CERBERUS/MERCURY)

Builders / handlers регистрируются декоратором @register_operation в модулях
apps.integration.operations.herriot|cerberus|mercury.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from django.utils.translation import gettext

PayloadBuilder = Callable[[dict], str]
ResultHandler = Callable[["OutboxEventLike", "PollResultLike"], None]


class DictionaryNotReadyError(Exception):
    """
    Справочник ВетИС ещё не загружен в локальный кэш (t2/prod). Временная
    ситуация: событие повторяется после refresh_vetis_dictionaries, а не
    уходит в ВетИС с локальными кодами вместо GUID.
    """


@dataclass(frozen=True)
class OperationSpec:
    event_type: str
    operation_code: str
    service: str = "herriot"
    service_name: str = "ApplicationManagementService"
    builder: PayloadBuilder | None = None
    on_complete: ResultHandler | None = None

    def build_body(self, payload: dict) -> str:
        if self.builder is None:
            raise NotImplementedError(
                gettext('OperationSpec({event_type}) не имеет builder. Реализуйте маппер в apps.integration.operations.<service>.').format(event_type=self.event_type)
            )
        return self.builder(payload)


_REGISTRY: dict[str, OperationSpec] = {}


def register_operation(spec: OperationSpec) -> OperationSpec:
    """Зарегистрировать спецификацию. Дубликаты event_type — ошибка."""
    if spec.event_type in _REGISTRY:
        existing = _REGISTRY[spec.event_type]
        if existing.operation_code == spec.operation_code:
            return existing  # идемпотентная регистрация — OK
        raise ValueError(
            gettext('event_type={event_type!r} уже зарегистрирован ({operation_code} vs {operation_code2})').format(event_type=spec.event_type, operation_code=existing.operation_code, operation_code2=spec.operation_code)
        )
    _REGISTRY[spec.event_type] = spec
    return spec


def get_operation(event_type: str) -> OperationSpec | None:
    return _REGISTRY.get(event_type)


def all_operations() -> dict[str, OperationSpec]:
    return dict(_REGISTRY)


# --- Forward refs для type hints (без runtime-зависимости от Django) ---
class OutboxEventLike:  # pragma: no cover
    pass


class PollResultLike:  # pragma: no cover
    pass
