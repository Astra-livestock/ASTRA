"""
Сервисный слой интеграции ВетИС.API.

Two-phase AMS state machine:

    [PENDING] ──submit──▶ [AWAITING_RESULT] ──poll──▶ [SENT]
                  │            │                        ▲
                  │            ├─ ACCEPTED/IN_PROCESS ──┘ (re-poll)
                  │            └─ REJECTED ──▶ [REJECTED]
                  └─ retryable error ──▶ [FAILED] ──retry──▶ [PENDING]
                                                        ↓
                                                  [DEAD_LETTER]

Публичный API:
    create_outbox_event(tenant, event_type, payload) → OutboxEvent
    process_outbox_event(event)  — submit-фаза (вызывается из outbox_retry task)
    poll_outbox_event(event)     — poll-фаза  (вызывается из outbox_poll task)
    VetisOutboxProcessor         — низкоуровневый класс для тестов и админки
"""
from __future__ import annotations

import structlog
from django.conf import settings
from django.utils import timezone

from .models import OutboxEvent, SyncLog
from .operations import get_operation
from .transport import (
    PollResult,
    SubmitResult,
    VetisAuthError,
    VetisError,
    VetisTransportError,
    VetisTTLExpired,
    VetisValidationError,
    get_vetis_client,
)

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Outbox helpers
# ---------------------------------------------------------------------------


def create_outbox_event(
    tenant,
    event_type: str,
    payload: dict,
    *,
    entity_type: str = "",
    entity_id=None,
) -> OutboxEvent:
    """
    Создать событие в Outbox для последующей отправки в ВетИС.

    Если для event_type есть OperationSpec — заполняем operation_code/service_name
    автоматически. Это позволяет в админке видеть бизнес-смысл события.
    """
    spec = get_operation(event_type)
    operation_code = spec.operation_code if spec else ""
    service_name = "ApplicationManagementService" if spec else ""

    event = OutboxEvent.objects.create(
        event_type=event_type,
        operation_code=operation_code,
        service_name=service_name,
        payload=payload,
        entity_type=entity_type,
        entity_id=entity_id,
        tenant=tenant,
    )
    logger.info(
        "outbox_event_created",
        event_id=str(event.id),
        event_type=event_type,
        operation=operation_code,
    )
    return event


# ---------------------------------------------------------------------------
# VetisOutboxProcessor — двухфазная state machine
# ---------------------------------------------------------------------------


class VetisOutboxProcessor:
    """
    Процессор outbox-событий поверх транспорта VetisClient.

    Никаких HTTP-знаний — только переходы статусов и логирование.
    Транспортные детали инкапсулированы в self.client.
    """

    def __init__(self, client=None):
        self.client = client or get_vetis_client()

    # ---------------- submit phase ----------------

    def submit_event(self, event: OutboxEvent) -> SubmitResult | None:
        """
        Phase 1: отправить заявку в ВетИС.

        Возвращает SubmitResult при успехе либо None если событие уже в
        терминальном состоянии (двойной вызов из retry-таска).
        """
        if event.status not in (
            OutboxEvent.EventStatus.PENDING,
            OutboxEvent.EventStatus.FAILED,
        ):
            logger.debug(
                "outbox_submit_skipped_non_pending",
                event_id=str(event.id), status=event.status,
            )
            return None

        spec = get_operation(event.event_type)
        if spec is None:
            self._log_sync(event, "submit", status="skipped",
                           details={"reason": f"unknown event_type {event.event_type}"})
            event.error = f"unknown event_type {event.event_type}"
            event.status = OutboxEvent.EventStatus.DEAD_LETTER
            event.save(update_fields=["error", "status", "updated_at"])
            return None

        try:
            body_xml = spec.build_body(event.payload)
        except Exception as exc:
            event.error = f"build_body failed: {exc}"
            event.status = OutboxEvent.EventStatus.DEAD_LETTER
            event.save(update_fields=["error", "status", "updated_at"])
            self._log_sync(event, "submit", status="error", error=str(exc))
            logger.error(
                "outbox_submit_build_failed",
                event_id=str(event.id), error=str(exc),
            )
            return None

        try:
            result = self.client.submit(
                operation_code=spec.operation_code,
                body_xml=body_xml,
                local_transaction_id=str(event.idempotency_key),
            )
        except VetisError as exc:
            self._handle_submit_error(event, exc)
            return None

        event.mark_submitted(result.application_id)
        self._log_sync(
            event, "submitApplicationRequest",
            status="ok",
            details={"application_id": result.application_id},
            response_xml=result.raw_response[:8000] if result.raw_response else "",
        )
        logger.info(
            "outbox_submitted",
            event_id=str(event.id),
            application_id=result.application_id,
            operation=spec.operation_code,
        )
        return result

    # ---------------- poll phase ----------------

    def poll_event(self, event: OutboxEvent) -> PollResult | None:
        """
        Phase 2: опросить статус заявки в ВетИС.

        При терминальном COMPLETED — вызывает on_complete-handler операции
        (например, сохраняет GUID/UUID в VetisEntityRef).
        """
        if event.status != OutboxEvent.EventStatus.AWAITING_RESULT:
            logger.debug(
                "outbox_poll_skipped_non_awaiting",
                event_id=str(event.id), status=event.status,
            )
            return None

        if not event.application_id:
            event.error = "application_id is empty for AWAITING_RESULT event"
            event.status = OutboxEvent.EventStatus.DEAD_LETTER
            event.save(update_fields=["error", "status", "updated_at"])
            return None

        # TTL проверка ДО запроса — не дёргаем ВетИС впустую.
        if event.expires_at and timezone.now() > event.expires_at:
            event.status = OutboxEvent.EventStatus.EXPIRED
            event.error = "Result TTL expired (3 days)"
            event.save(update_fields=["status", "error", "updated_at"])
            self._log_sync(event, "receiveApplicationResultRequest",
                           status="expired", error="TTL expired")
            return None

        try:
            result = self.client.poll(event.application_id)
        except VetisError as exc:
            self._handle_poll_error(event, exc)
            return None

        self._log_sync(
            event, "receiveApplicationResultRequest",
            status="ok",
            details={"state": result.state, "errors": result.errors},
            response_xml=result.raw_response[:8000] if result.raw_response else "",
        )

        if not result.is_terminal:
            event.mark_in_process()
            return result

        # Терминальное состояние — обновляем event в финальный статус
        spec = get_operation(event.event_type)
        if result.state == "COMPLETED":
            event.mark_sent(result={"state": result.state, "data_xml": result.result_data_xml})
            if spec and spec.on_complete:
                try:
                    spec.on_complete(event, result)
                except Exception as exc:
                    logger.error(
                        "outbox_on_complete_failed",
                        event_id=str(event.id),
                        error=str(exc),
                    )
            logger.info(
                "outbox_completed",
                event_id=str(event.id),
                application_id=event.application_id,
            )
        elif result.state == "REJECTED":
            reason = "; ".join(result.errors) or "rejected by VetIS"
            event.mark_rejected(reason=reason, result={"errors": result.errors})
            logger.warning(
                "outbox_rejected",
                event_id=str(event.id),
                application_id=event.application_id,
                errors=result.errors,
            )
        else:
            # Неизвестный терминальный state — на всякий пожарный считаем mock-fault
            event.error = f"unexpected terminal state: {result.state}"
            event.status = OutboxEvent.EventStatus.DEAD_LETTER
            event.save(update_fields=["error", "status", "updated_at"])
        return result

    # ---------------- error handlers ----------------

    def _handle_submit_error(self, event: OutboxEvent, exc: VetisError):
        event.error = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, (VetisAuthError, VetisValidationError)):
            event.status = OutboxEvent.EventStatus.DEAD_LETTER
            event.save(update_fields=["status", "error", "updated_at"])
            self._log_sync(event, "submit", status="rejected", error=str(exc))
            logger.warning(
                "outbox_submit_non_retryable",
                event_id=str(event.id), error=str(exc),
            )
        elif isinstance(exc, VetisTransportError):
            event.schedule_retry()
            self._log_sync(event, "submit", status="error", error=str(exc))
            logger.warning(
                "outbox_submit_transport_retry",
                event_id=str(event.id),
                attempts=event.attempts, error=str(exc),
            )
        else:
            event.schedule_retry()
            self._log_sync(event, "submit", status="error", error=str(exc))
            logger.warning(
                "outbox_submit_fault_retry",
                event_id=str(event.id),
                attempts=event.attempts, error=str(exc),
            )

    def _handle_poll_error(self, event: OutboxEvent, exc: VetisError):
        if isinstance(exc, VetisTTLExpired):
            event.status = OutboxEvent.EventStatus.EXPIRED
            event.error = str(exc)
            event.save(update_fields=["status", "error", "updated_at"])
            self._log_sync(event, "poll", status="expired", error=str(exc))
            return
        # Любая другая ошибка polling — schedule_next_poll, без увеличения
        # attempts (это не submit-ретрай).
        event.error = f"{type(exc).__name__}: {exc}"
        event.save(update_fields=["error", "updated_at"])
        event.schedule_next_poll()
        self._log_sync(event, "poll", status="error", error=str(exc))
        logger.warning(
            "outbox_poll_error",
            event_id=str(event.id),
            poll_attempts=event.poll_attempts,
            error=str(exc),
        )

    # ---------------- utilities ----------------

    def _log_sync(
        self,
        event: OutboxEvent,
        operation: str,
        *,
        status: str,
        details: dict | None = None,
        error: str = "",
        response_xml: str = "",
        request_xml: str = "",
    ):
        SyncLog.objects.create(
            direction=SyncLog.Direction.OUTBOUND,
            system="herriot",
            operation=operation,
            event_type=event.event_type,
            entity_type=event.entity_type,
            entity_id=event.entity_id,
            application_id=event.application_id,
            status=status,
            details=details or {},
            error=error,
            request_xml=request_xml,
            response_xml=response_xml,
            tenant=event.tenant,
        )


# ---------------------------------------------------------------------------
# Public facades — используются Celery-задачами
# ---------------------------------------------------------------------------


def process_outbox_event(event: OutboxEvent):
    """
    Submit-фаза. Вызывается из задачи `outbox_retry`.

    Если HERRIOT_ENABLED=False — событие сразу помечается как sent (no-op
    режим для dev/staging без боевой интеграции).
    """
    if not getattr(settings, "HERRIOT_ENABLED", False):
        event.mark_sent()
        SyncLog.objects.create(
            direction=SyncLog.Direction.OUTBOUND,
            system="herriot",
            operation="noop",
            event_type=event.event_type,
            entity_type=event.entity_type,
            entity_id=event.entity_id,
            status="skipped",
            details={"reason": "HERRIOT_ENABLED=False"},
            tenant=event.tenant,
        )
        return

    try:
        processor = VetisOutboxProcessor()
        processor.submit_event(event)
    except Exception as exc:
        # Защитный перехват — не должно достигаться, но если транспорт
        # бросит непредусмотренное исключение, не теряем событие.
        event.error = f"unexpected: {exc}"
        event.schedule_retry()
        logger.error(
            "outbox_submit_unexpected_exception",
            event_id=str(event.id), error=str(exc),
        )


def poll_outbox_event(event: OutboxEvent):
    """Poll-фаза. Вызывается из задачи `outbox_poll_results`."""
    if not getattr(settings, "HERRIOT_ENABLED", False):
        # В no-op режиме до polling никогда не доходит, но на всякий случай.
        return
    try:
        processor = VetisOutboxProcessor()
        processor.poll_event(event)
    except Exception as exc:
        event.error = f"unexpected poll: {exc}"
        event.schedule_next_poll()
        logger.error(
            "outbox_poll_unexpected_exception",
            event_id=str(event.id), error=str(exc),
        )
