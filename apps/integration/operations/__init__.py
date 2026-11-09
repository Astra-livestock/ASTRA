"""
Реестр операций ВетИС.API.

Каждое бизнес-событие (animal.created, vet_action.created, ...)
имеет соответствующую SOAP-операцию Хорриот. Реестр позволяет
изолировать state machine от знаний о конкретных операциях.

Использование:
    from apps.integration.operations import get_operation
    spec = get_operation("animal.created")
    body_xml = spec.builder(payload)
    spec.on_complete(outbox_event, result_xml)  # сохранить guid/uuid
"""
from .base import OperationSpec, get_operation, register_operation
from . import herriot  # noqa: F401  — регистрирует все операции при импорте

__all__ = ["OperationSpec", "get_operation", "register_operation"]
