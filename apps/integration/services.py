"""
Сервисный слой интеграций (§3.4).
VetISClient — заглушка для отправки событий в ФГИС ВетИС / Хорриот.
"""

import structlog

from .models import OutboxEvent, SyncLog

logger = structlog.get_logger(__name__)


def create_outbox_event(tenant, event_type: str, payload: dict) -> OutboxEvent:
    """Создать событие в Outbox для последующей отправки."""
    event = OutboxEvent.objects.create(
        event_type=event_type,
        payload=payload,
        tenant=tenant,
    )
    logger.info("outbox_event_created", event_id=str(event.id), event_type=event_type)
    return event


class VetISClient:
    """
    Заглушка клиента ВетИС API.
    В production заменяется реальным HTTP-клиентом.
    Поддерживает idempotency_key (TABLE 8).
    """

    def __init__(self, base_url: str = "", api_key: str = ""):
        self.base_url = base_url
        self.api_key = api_key

    def send_event(self, outbox_event: OutboxEvent) -> dict:
        """
        Отправить событие в ВетИС.
        Возвращает dict с результатом: {"success": True/False, "response": ...}
        """
        logger.info(
            "vetis_send_event",
            event_id=str(outbox_event.id),
            idempotency_key=str(outbox_event.idempotency_key),
            event_type=outbox_event.event_type,
        )

        # Заглушка: в production здесь HTTP-запрос
        # с заголовком X-Idempotency-Key: {outbox_event.idempotency_key}
        return {
            "success": True,
            "response": {"status": "accepted", "external_id": None},
        }

    def send_batch(self, outbox_events: list[OutboxEvent]) -> dict:
        """
        Пакетная отправка событий.
        Partial batch failure: accepted + rejected списки (TABLE 8).
        """
        accepted = []
        rejected = []

        for event in outbox_events:
            result = self.send_event(event)
            if result["success"]:
                accepted.append(event)
            else:
                rejected.append(event)

        return {"accepted": accepted, "rejected": rejected}


def process_outbox_event(outbox_event: OutboxEvent):
    """Обработать одно Outbox-событие: отправить и обновить статус."""
    client = VetISClient()

    try:
        result = client.send_event(outbox_event)

        if result["success"]:
            outbox_event.mark_sent()
            SyncLog.objects.create(
                direction="outbound",
                system="vetis",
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
                system="vetis",
                event_type=outbox_event.event_type,
                status="error",
                error=outbox_event.error,
                tenant=outbox_event.tenant,
            )
            logger.warning("outbox_event_failed", event_id=str(outbox_event.id))

    except Exception as e:
        outbox_event.error = str(e)
        outbox_event.schedule_retry()
        logger.error("outbox_event_exception", event_id=str(outbox_event.id), error=str(e))
