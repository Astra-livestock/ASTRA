"""
Сервисный слой интеграций (§3.4).
HerriotAdapter — HTTP-клиент для ФГИС ВетИС / Хорриот.
Outbox helpers — создание и обработка outbox-событий.
"""

import structlog
from django.conf import settings

from .models import OutboxEvent, SyncLog

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Outbox helpers
# ---------------------------------------------------------------------------

def create_outbox_event(tenant, event_type: str, payload: dict) -> OutboxEvent:
    """Создать событие в Outbox для последующей отправки."""
    event = OutboxEvent.objects.create(
        event_type=event_type,
        payload=payload,
        tenant=tenant,
    )
    logger.info("outbox_event_created", event_id=str(event.id), event_type=event_type)
    return event


# ---------------------------------------------------------------------------
# HerriotAdapter — HTTP-клиент ВетИС / Хорриот
# ---------------------------------------------------------------------------

class HerriotAdapter:
    """
    Клиент API ФГИС ВетИС / Хорриот (§3.4, TABLE 8).
    Конфигурация через settings.HERRIOT_*.
    Использует httpx для HTTP-запросов с idempotency_key.
    """

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        api_login: str | None = None,
        issuer_id: str | None = None,
        timeout: int | None = None,
    ):
        self.base_url = (base_url or getattr(settings, "HERRIOT_API_URL", "")).rstrip("/")
        self.api_key = api_key or getattr(settings, "HERRIOT_API_KEY", "")
        self.api_login = api_login or getattr(settings, "HERRIOT_API_LOGIN", "")
        self.issuer_id = issuer_id or getattr(settings, "HERRIOT_ISSUER_ID", "")
        self.timeout = timeout or getattr(settings, "HERRIOT_TIMEOUT", 30)

    def _get_headers(self, idempotency_key: str | None = None) -> dict:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"ApiKey {self.api_key}",
        }
        if self.api_login:
            headers["X-API-Login"] = self.api_login
        if self.issuer_id:
            headers["X-Issuer-ID"] = self.issuer_id
        if idempotency_key:
            headers["X-Idempotency-Key"] = idempotency_key
        return headers

    def _request(self, method: str, path: str, payload: dict | None = None,
                 idempotency_key: str | None = None) -> dict:
        """
        Выполнить HTTP-запрос к API Хорриот.
        Возвращает {"success": bool, "status_code": int, "response": dict}.
        """
        import httpx

        url = f"{self.base_url}{path}"
        headers = self._get_headers(idempotency_key)

        try:
            with httpx.Client(timeout=self.timeout) as client:
                response = client.request(method, url, json=payload, headers=headers)

            body = response.json() if response.content else {}

            if response.is_success:
                return {
                    "success": True,
                    "status_code": response.status_code,
                    "response": body,
                }

            logger.warning(
                "herriot_api_error",
                url=url,
                status_code=response.status_code,
                body=body,
            )
            return {
                "success": False,
                "status_code": response.status_code,
                "response": body,
            }

        except httpx.TimeoutException as exc:
            logger.error("herriot_timeout", url=url, error=str(exc))
            return {"success": False, "status_code": 0, "response": {"error": f"Timeout: {exc}"}}

        except httpx.HTTPError as exc:
            logger.error("herriot_http_error", url=url, error=str(exc))
            return {"success": False, "status_code": 0, "response": {"error": str(exc)}}

    # --- Публичные методы API Хорриот ---

    def register_animal(self, payload: dict, idempotency_key: str | None = None) -> dict:
        """Регистрация животного в Хорриот."""
        return self._request("POST", "/api/v2/animals/register", payload, idempotency_key)

    def register_identifier(self, payload: dict, idempotency_key: str | None = None) -> dict:
        """Регистрация средства маркирования."""
        return self._request("POST", "/api/v2/identifiers/register", payload, idempotency_key)

    def register_vet_event(self, payload: dict, idempotency_key: str | None = None) -> dict:
        """Регистрация ветеринарного события."""
        return self._request("POST", "/api/v2/vet-events/register", payload, idempotency_key)

    def register_transfer(self, payload: dict, idempotency_key: str | None = None) -> dict:
        """Регистрация перемещения."""
        return self._request("POST", "/api/v2/transfers/register", payload, idempotency_key)

    def register_weighing(self, payload: dict, idempotency_key: str | None = None) -> dict:
        """Регистрация взвешивания."""
        return self._request("POST", "/api/v2/weighings/register", payload, idempotency_key)

    def register_culling(self, payload: dict, idempotency_key: str | None = None) -> dict:
        """Регистрация выбраковки/выбытия."""
        return self._request("POST", "/api/v2/culling/register", payload, idempotency_key)

    def get_animal_status(self, external_id: str) -> dict:
        """Получить статус животного в Хорриот."""
        return self._request("GET", f"/api/v2/animals/{external_id}/status")

    def send_event(self, outbox_event: OutboxEvent) -> dict:
        """
        Диспетчер: направляет OutboxEvent в нужный endpoint по event_type.
        Совместимость с process_outbox_event().
        """
        event_type = outbox_event.event_type
        payload = outbox_event.payload
        idem_key = str(outbox_event.idempotency_key)

        dispatch = {
            "animal.created": self.register_animal,
            "animal.updated": self.register_animal,
            "identifier.created": self.register_identifier,
            "vet_action.created": self.register_vet_event,
            "transfer.created": self.register_transfer,
            "weighing.created": self.register_weighing,
            "culling.created": self.register_culling,
        }

        handler = dispatch.get(event_type)
        if not handler:
            logger.warning("herriot_unknown_event_type", event_type=event_type)
            return {"success": True, "response": {"status": "skipped", "reason": "unknown_event_type"}}

        return handler(payload, idempotency_key=idem_key)


# ---------------------------------------------------------------------------
# Outbox event processing
# ---------------------------------------------------------------------------

def process_outbox_event(outbox_event: OutboxEvent):
    """Обработать одно Outbox-событие: отправить через HerriotAdapter и обновить статус."""
    enabled = getattr(settings, "HERRIOT_ENABLED", False)

    if not enabled:
        # Если интеграция отключена — сразу помечаем как отправленное (noop)
        outbox_event.mark_sent()
        SyncLog.objects.create(
            direction="outbound",
            system="herriot",
            event_type=outbox_event.event_type,
            status="skipped",
            details={"reason": "HERRIOT_ENABLED=False"},
            tenant=outbox_event.tenant,
        )
        return

    adapter = HerriotAdapter()

    try:
        result = adapter.send_event(outbox_event)

        if result["success"]:
            outbox_event.mark_sent()
            SyncLog.objects.create(
                direction="outbound",
                system="herriot",
                event_type=outbox_event.event_type,
                status="ok",
                details=result.get("response", {}),
                tenant=outbox_event.tenant,
            )
            logger.info("outbox_event_sent", event_id=str(outbox_event.id))
        else:
            outbox_event.error = str(result.get("response", "Unknown error"))
            outbox_event.schedule_retry()
            SyncLog.objects.create(
                direction="outbound",
                system="herriot",
                event_type=outbox_event.event_type,
                status="error",
                error=outbox_event.error,
                details={"status_code": result.get("status_code")},
                tenant=outbox_event.tenant,
            )
            logger.warning("outbox_event_failed", event_id=str(outbox_event.id))

    except Exception as e:
        outbox_event.error = str(e)
        outbox_event.schedule_retry()
        logger.error("outbox_event_exception", event_id=str(outbox_event.id), error=str(e))
