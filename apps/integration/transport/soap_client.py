"""
Реальный SOAP-клиент ВетИС.API для T2 / prod.

Зачем не zeep:
    - WSDL Хорриот сложный (десятки импортов CDM-схем);
    - zeep плохо дружит с WS-Security UsernameToken Digest;
    - debug ошибок в zeep требует чтения сгенерированных классов.
    Вручную через httpx + lxml — 200 строк, прозрачно, тестируется.

Контракт:
    submit() / poll() возвращают типизированный результат либо бросают
    подкласс VetisError. Решение о ретрае принимает вышестоящий слой
    по `exception.is_retryable`.
"""
from __future__ import annotations

import time

import httpx
import structlog

from .base import PollResult, SubmitResult, VetisClient
from .envelope import (
    build_receive_envelope,
    build_submit_envelope,
    parse_receive_response,
    parse_submit_response,
)
from .exceptions import (
    VetisAuthError,
    VetisFault,
    VetisTransportError,
    VetisValidationError,
)
from .wsse import build_username_token

logger = structlog.get_logger(__name__)

TERMINAL_STATES = {"COMPLETED", "REJECTED"}

SERVICE_ID_BY_OPERATION = {
    "AMS.HRT.1.RegisterAnimal": "hrt-application-service",
    "AMS.HRT.1.ModifyAnimalRegistration": "hrt-application-service",
    "AMS.HRT.1.RegisterAnimalMovementEvent": "hrt-application-service",
    "AMS.HRT.1.TerminateAnimalRegistration": "hrt-application-service",
    "AMS.HRT.2.RegisterAnimalIdentificationMeans": "hrt-application-service",
    "AMS.HRT.3.RegisterAnimalVeterinaryEvent": "hrt-application-service",
    "AMS.HRT.GetAnimalRegistrationChangesList": "hrt-application-service",
    "AMS.HRT.GetAnimalVeterinaryEventChangesList": "hrt-application-service",
}


class SoapVetisClient(VetisClient):
    """
    SOAP-клиент ApplicationManagementService.

    Конструктор:
        base_url   — корневой URL шлюза, например https://api2.vetrf.ru:8002
        username   — логин ВетИС-пользователя (WS-Security)
        password   — пароль (WS-Security; никогда не логируется)
        api_key    — apiKey интегратора, идёт в SOAP-теле
        issuer_id  — issuerId организации
        timeout    — секунд на один HTTP-вызов
    """

    env = "soap"

    AMS_PATH = "/platform/services/2.0/ApplicationManagementService"

    def __init__(
        self,
        *,
        base_url: str,
        username: str,
        password: str,
        api_key: str,
        issuer_id: str,
        timeout: int = 30,
        ams_path: str | None = None,
    ):
        if not base_url:
            raise ValueError("base_url is required")
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.api_key = api_key
        self.issuer_id = issuer_id
        self.timeout = timeout
        if ams_path:
            self.AMS_PATH = ams_path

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
        service_id = SERVICE_ID_BY_OPERATION.get(operation_code, "hrt-application-service")
        token = build_username_token(self.username, self.password)
        envelope = build_submit_envelope(
            token=token,
            api_key=self.api_key,
            issuer_id=self.issuer_id,
            service_id=service_id,
            local_transaction_id=local_transaction_id,
            body_xml=body_xml,
        )
        xml_bytes = self._post(
            envelope,
            soap_action="submitApplicationRequest",
            operation=operation_code,
            local_transaction_id=local_transaction_id,
        )
        parsed = parse_submit_response(xml_bytes)
        return SubmitResult(
            application_id=parsed["application_id"],
            raw_response=parsed["raw"],
        )

    def poll(self, application_id: str) -> PollResult:
        token = build_username_token(self.username, self.password)
        envelope = build_receive_envelope(
            token=token,
            api_key=self.api_key,
            issuer_id=self.issuer_id,
            application_id=application_id,
        )
        xml_bytes = self._post(
            envelope,
            soap_action="receiveApplicationResultRequest",
            operation="receiveApplicationResultRequest",
            local_transaction_id=application_id,
        )
        parsed = parse_receive_response(xml_bytes)
        state = parsed["state"]
        return PollResult(
            state=state,
            is_terminal=state in TERMINAL_STATES,
            result_data_xml=parsed["result_data_xml"],
            errors=parsed["errors"],
            raw_response=parsed["raw"],
        )

    def healthcheck(self) -> bool:
        """HEAD на AMS-эндпоинт — быстрый pulse-check без тяжёлого SOAP."""
        url = f"{self.base_url}{self.AMS_PATH}"
        try:
            with httpx.Client(timeout=5) as client:
                response = client.head(url)
            return response.status_code < 500
        except httpx.HTTPError:
            return False

    # ------------------------------------------------------------------
    # HTTP layer
    # ------------------------------------------------------------------

    def _post(
        self,
        envelope: bytes,
        *,
        soap_action: str,
        operation: str,
        local_transaction_id: str,
    ) -> bytes:
        """POST SOAP-конверта и базовая обработка ошибок."""
        url = f"{self.base_url}{self.AMS_PATH}"
        headers = {
            "Content-Type": 'text/xml; charset="utf-8"',
            "SOAPAction": f'"{soap_action}"',
            "Accept": "text/xml, application/soap+xml",
            "User-Agent": "FarmTrack-VetIS-Client/1.0",
        }

        started = time.monotonic()
        try:
            with httpx.Client(timeout=self.timeout, verify=True) as client:
                response = client.post(url, content=envelope, headers=headers)
        except httpx.TimeoutException as exc:
            duration = int((time.monotonic() - started) * 1000)
            logger.warning(
                "vetis_timeout",
                url=url, operation=operation, duration_ms=duration,
                local_transaction_id=local_transaction_id,
            )
            raise VetisTransportError(f"VetIS timeout: {exc}") from exc
        except httpx.HTTPError as exc:
            duration = int((time.monotonic() - started) * 1000)
            logger.warning(
                "vetis_transport_error",
                url=url, operation=operation, duration_ms=duration,
                local_transaction_id=local_transaction_id, error=str(exc),
            )
            raise VetisTransportError(f"VetIS HTTP error: {exc}") from exc

        duration = int((time.monotonic() - started) * 1000)
        logger.info(
            "vetis_request",
            url=url, operation=operation, status=response.status_code,
            duration_ms=duration, local_transaction_id=local_transaction_id,
        )

        # 401/403 — креды/apiKey невалидны
        if response.status_code in (401, 403):
            raise VetisAuthError(
                f"VetIS auth rejected ({response.status_code})",
                fault_code=str(response.status_code),
                fault_string=response.text[:500],
            )

        # 400 — XSD/валидация
        if response.status_code == 400:
            raise VetisValidationError(
                f"VetIS validation rejected: {response.text[:500]}",
                fault_code="400",
                fault_string=response.text[:500],
            )

        # 5xx — транспортная ошибка → ретрай
        if response.status_code >= 500:
            raise VetisTransportError(
                f"VetIS server error {response.status_code}: {response.text[:500]}",
                fault_code=str(response.status_code),
            )

        # 2xx — даже при HTTP 200 SOAP может содержать Fault; парсер бросит.
        if response.status_code != 200:
            raise VetisFault(
                f"Unexpected HTTP status {response.status_code}",
                fault_code=str(response.status_code),
                fault_string=response.text[:500],
            )

        return response.content
