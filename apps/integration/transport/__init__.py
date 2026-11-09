"""
Транспортный слой ВетИС.API.

Публичный API:
    get_vetis_client(service)  — фабрика клиента по settings.VETIS_ENV
    VetisClient                — ABC контракт всех клиентов
    VetisError, VetisFault, VetisAuthError, VetisTransportError, VetisTTLExpired
    SubmitResult, PollResult   — типизированные ответы

Поддерживаемые окружения (settings.VETIS_ENV):
    mock — in-process симулятор T2 для unit-тестов и dev
    t2   — реальный тестовый контур api2.vetrf.ru:8002
    prod — продакшн api.vetrf.ru
"""
from .base import PollResult, SubmitResult, VetisClient
from .exceptions import (
    VetisAuthError,
    VetisError,
    VetisFault,
    VetisTransportError,
    VetisTTLExpired,
    VetisValidationError,
)
from .factory import get_vetis_client

__all__ = [
    "VetisClient",
    "VetisError",
    "VetisFault",
    "VetisAuthError",
    "VetisTransportError",
    "VetisTTLExpired",
    "VetisValidationError",
    "PollResult",
    "SubmitResult",
    "get_vetis_client",
]
