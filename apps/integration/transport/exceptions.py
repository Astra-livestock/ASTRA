"""
Иерархия исключений транспортного слоя ВетИС.

Дизайн:
    VetisError (base)
    ├── VetisTransportError    — сеть/таймаут/HTTP 5xx → ретраить
    ├── VetisAuthError         — WS-Security/apiKey невалидны → НЕ ретраить
    ├── VetisValidationError   — XSD/бизнес-валидация payload → НЕ ретраить
    ├── VetisFault             — generic SOAP Fault от ВетИС
    └── VetisTTLExpired        — заявка не дождалась результата за 3 дня

Сервис AMS-state-machine использует тип исключения для решения о ретрае.
"""
from __future__ import annotations


class VetisError(Exception):
    """Базовое исключение всех вызовов ВетИС.API."""

    def __init__(
        self,
        message: str,
        *,
        fault_code: str = "",
        fault_string: str = "",
        details: dict | None = None,
    ):
        super().__init__(message)
        self.fault_code = fault_code
        self.fault_string = fault_string
        self.details = details or {}

    @property
    def is_retryable(self) -> bool:
        """По умолчанию ретрай разрешён; подклассы переопределяют."""
        return True


class VetisTransportError(VetisError):
    """Сетевая ошибка / таймаут / 5xx — можно ретраить."""

    @property
    def is_retryable(self) -> bool:
        return True


class VetisAuthError(VetisError):
    """
    WS-Security UsernameToken отклонён, apiKey/issuerId невалидны.

    Нет смысла ретраить — нужно вмешательство админа (обновить креды).
    """

    @property
    def is_retryable(self) -> bool:
        return False


class VetisValidationError(VetisError):
    """
    XSD-нарушение или бизнес-валидация ВетИС (REJECTED).

    Ретраить бессмысленно — данные не пройдут и при повторе.
    """

    @property
    def is_retryable(self) -> bool:
        return False


class VetisFault(VetisError):
    """
    Generic SOAP Fault, не покрытый специализированными подклассами.

    По умолчанию ретраим — для безопасности; в Sentry разберёмся.
    """

    @property
    def is_retryable(self) -> bool:
        return True


class VetisTTLExpired(VetisError):
    """
    receiveApplicationResultRequest вернул "результат не найден" по истечении
    TTL (3 дня от submitted_at). Заявка считается потерянной.
    """

    @property
    def is_retryable(self) -> bool:
        return False
