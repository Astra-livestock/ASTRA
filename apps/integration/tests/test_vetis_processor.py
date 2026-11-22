"""
Интеграционные тесты VetisOutboxProcessor: full state machine.

Покрытие:
    - submit_event: PENDING → AWAITING_RESULT, applicationId сохраняется
    - poll_event: AWAITING_RESULT → SENT, on_complete пишет VetisEntityRef
    - poll_event с REJECTED → status=REJECTED
    - submit_event с unknown event_type → DEAD_LETTER
    - submit_event с VetisAuthError → DEAD_LETTER (нет ретрая)
    - submit_event с VetisTransportError → FAILED + schedule_retry
    - poll_event с истёкшим TTL → EXPIRED
    - process_outbox_event(HERRIOT_ENABLED=False) → mark_sent skipped
"""
import uuid
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone

from apps.accounts.tests.factories import TenantFactory
from apps.integration.models import OutboxEvent, SyncLog, VetisEntityRef
from apps.integration.services import (
    VetisOutboxProcessor,
    create_outbox_event,
    poll_outbox_event,
    process_outbox_event,
)
from apps.integration.transport.exceptions import (
    VetisAuthError,
    VetisTransportError,
)
from apps.integration.transport.mock_client import MockVetisClient


@pytest.fixture(autouse=True)
def _reset_mock():
    MockVetisClient.reset()
    yield
    MockVetisClient.reset()


@pytest.fixture
def tenant(db):
    return TenantFactory()


@pytest.fixture
def fast_mock(monkeypatch):
    monkeypatch.setattr(MockVetisClient, "HAPPY_DELAY_SEC", 0.02)
    return MockVetisClient(scenario="happy")


@pytest.mark.django_db
class TestCreateOutboxEvent:
    def test_resolves_operation_code_from_registry(self, tenant):
        event = create_outbox_event(
            tenant=tenant,
            event_type="animal.created",
            payload={"animal_id": "x", "species_code": "sheep", "sex": "male", "date_of_birth": "2025-01-01"},
        )
        assert event.operation_code == "AMS.HRT.1.RegisterAnimal"
        assert event.service_name == "ApplicationManagementService"

    def test_unknown_event_type_kept_blank(self, tenant):
        event = create_outbox_event(
            tenant=tenant, event_type="unknown.event", payload={},
        )
        assert event.operation_code == ""


@pytest.mark.django_db
class TestSubmitPhase:
    def test_submit_transitions_to_awaiting_result(self, tenant, fast_mock):
        event = create_outbox_event(
            tenant=tenant, event_type="animal.created",
            payload={"animal_id": "a-1", "species_code": "sheep",
                     "sex": "male", "date_of_birth": "2025-01-01"},
        )
        proc = VetisOutboxProcessor(client=fast_mock)
        result = proc.submit_event(event)

        event.refresh_from_db()
        assert event.status == OutboxEvent.EventStatus.AWAITING_RESULT
        assert event.application_id == result.application_id
        assert event.submitted_at is not None
        assert event.expires_at == event.submitted_at + timedelta(days=3)
        assert event.next_poll_at is not None

    def test_submit_logs_sync_record(self, tenant, fast_mock):
        event = create_outbox_event(
            tenant=tenant, event_type="animal.created",
            payload={"animal_id": "a", "species_code": "s",
                     "sex": "male", "date_of_birth": "2025-01-01"},
        )
        VetisOutboxProcessor(client=fast_mock).submit_event(event)
        log = SyncLog.objects.filter(operation="submitApplicationRequest").first()
        assert log is not None
        assert log.status == "ok"
        assert log.application_id == event.application_id

    def test_unknown_event_type_goes_to_dead_letter(self, tenant, fast_mock):
        event = create_outbox_event(
            tenant=tenant, event_type="weird.unknown", payload={},
        )
        VetisOutboxProcessor(client=fast_mock).submit_event(event)
        event.refresh_from_db()
        assert event.status == OutboxEvent.EventStatus.DEAD_LETTER
        assert "unknown event_type" in event.error

    def test_auth_error_goes_to_dead_letter_no_retry(self, tenant, fast_mock):
        event = create_outbox_event(
            tenant=tenant, event_type="animal.created",
            payload={"animal_id": "a", "species_code": "s",
                     "sex": "male", "date_of_birth": "2025-01-01"},
        )
        with patch.object(fast_mock, "submit", side_effect=VetisAuthError("bad creds")):
            VetisOutboxProcessor(client=fast_mock).submit_event(event)
        event.refresh_from_db()
        assert event.status == OutboxEvent.EventStatus.DEAD_LETTER
        assert event.attempts == 0  # не было попыток retry

    def test_transport_error_schedules_retry(self, tenant, fast_mock):
        event = create_outbox_event(
            tenant=tenant, event_type="animal.created",
            payload={"animal_id": "a", "species_code": "s",
                     "sex": "male", "date_of_birth": "2025-01-01"},
        )
        with patch.object(fast_mock, "submit", side_effect=VetisTransportError("timeout")):
            VetisOutboxProcessor(client=fast_mock).submit_event(event)
        event.refresh_from_db()
        assert event.status == OutboxEvent.EventStatus.FAILED
        assert event.attempts == 1
        assert event.next_retry_at is not None

    def test_build_body_failure_goes_to_dead_letter(self, tenant, fast_mock):
        event = create_outbox_event(
            tenant=tenant, event_type="animal.created",
            payload={},  # нет обязательных полей
        )
        VetisOutboxProcessor(client=fast_mock).submit_event(event)
        event.refresh_from_db()
        assert event.status == OutboxEvent.EventStatus.DEAD_LETTER
        assert "build_body" in event.error.lower() or "обязательное" in event.error.lower()


@pytest.mark.django_db
class TestPollPhase:
    def _create_submitted(self, tenant, client, event_type="animal.created", payload=None):
        if payload is None:
            payload = {
                "animal_id": str(uuid.uuid4()), "species_code": "sheep",
                "sex": "male", "date_of_birth": "2025-01-01",
            }
        event = create_outbox_event(tenant=tenant, event_type=event_type, payload=payload)
        VetisOutboxProcessor(client=client).submit_event(event)
        event.refresh_from_db()
        return event

    def test_poll_completed_marks_sent(self, tenant, fast_mock):
        import time
        event = self._create_submitted(tenant, fast_mock)
        time.sleep(0.05)  # ждём чтобы mock перешёл в COMPLETED
        VetisOutboxProcessor(client=fast_mock).poll_event(event)
        event.refresh_from_db()
        assert event.status == OutboxEvent.EventStatus.SENT
        assert event.application_state == OutboxEvent.ApplicationState.COMPLETED

    def test_poll_completed_creates_entity_ref(self, tenant, fast_mock):
        import time
        event = self._create_submitted(tenant, fast_mock)
        animal_id = event.payload["animal_id"]
        time.sleep(0.05)
        VetisOutboxProcessor(client=fast_mock).poll_event(event)

        ref = VetisEntityRef.objects.get(
            local_entity_type="animal", local_entity_id=animal_id,
        )
        assert ref.entity_guid
        assert ref.record_uuid

    def test_poll_in_process_schedules_next_poll(self, tenant, fast_mock, monkeypatch):
        # Часы мока стоят: опрос идёт «сразу после submit» при любой загрузке машины.
        # С реальными часами при задержке мока 0,02 с медленный опрос получал COMPLETED.
        monkeypatch.setattr(MockVetisClient, "clock", staticmethod(lambda: 1000.0))
        event = self._create_submitted(tenant, fast_mock)
        # Сразу после submit — ACCEPTED → schedule_next_poll
        VetisOutboxProcessor(client=fast_mock).poll_event(event)
        event.refresh_from_db()
        assert event.status == OutboxEvent.EventStatus.AWAITING_RESULT
        assert event.poll_attempts >= 1

    def test_poll_rejected_marks_rejected(self, tenant, monkeypatch):
        import time
        from dataclasses import replace

        from apps.integration.operations import base as ops_base

        monkeypatch.setattr(MockVetisClient, "HAPPY_DELAY_SEC", 0.02)
        client = MockVetisClient()
        event = create_outbox_event(
            tenant=tenant, event_type="animal.created",
            payload={
                "animal_id": str(uuid.uuid4()), "species_code": "s",
                "sex": "male", "date_of_birth": "2025-01-01",
            },
        )
        # frozen dataclass не патчится — подменяем запись в реестре копией
        # с builder, возвращающим маркер scenario_reject для MockVetisClient.
        original_spec = ops_base._REGISTRY["animal.created"]
        reject_spec = replace(original_spec, builder=lambda payload: "<scenario_reject/>")
        monkeypatch.setitem(ops_base._REGISTRY, "animal.created", reject_spec)

        VetisOutboxProcessor(client=client).submit_event(event)
        time.sleep(0.05)
        VetisOutboxProcessor(client=client).poll_event(event)
        event.refresh_from_db()
        assert event.status == OutboxEvent.EventStatus.REJECTED

    def test_expired_ttl_marks_expired(self, tenant, fast_mock):
        event = self._create_submitted(tenant, fast_mock)
        # Откатываем expires_at в прошлое
        event.expires_at = timezone.now() - timedelta(hours=1)
        event.save(update_fields=["expires_at"])

        VetisOutboxProcessor(client=fast_mock).poll_event(event)
        event.refresh_from_db()
        assert event.status == OutboxEvent.EventStatus.EXPIRED


@pytest.mark.django_db
class TestProcessOutboxEventFacade:
    def test_disabled_keeps_event_pending(self, tenant):
        from django.test.utils import override_settings
        event = OutboxEvent.objects.create(
            event_type="animal.created", payload={}, tenant=tenant,
        )
        with override_settings(HERRIOT_ENABLED=False):
            process_outbox_event(event)
        event.refresh_from_db()
        assert event.status == OutboxEvent.EventStatus.PENDING

    def test_enabled_uses_processor(self, tenant, fast_mock, monkeypatch):
        from django.test.utils import override_settings

        # Заставляем фабрику вернуть наш fast_mock
        from apps.integration import services
        monkeypatch.setattr(services, "get_vetis_client", lambda: fast_mock)

        event = create_outbox_event(
            tenant=tenant, event_type="animal.created",
            payload={"animal_id": "a", "species_code": "s",
                     "sex": "male", "date_of_birth": "2025-01-01"},
        )
        with override_settings(HERRIOT_ENABLED=True):
            process_outbox_event(event)
        event.refresh_from_db()
        assert event.status == OutboxEvent.EventStatus.AWAITING_RESULT

    def test_poll_facade_disabled_is_noop(self, tenant):
        from django.test.utils import override_settings
        event = OutboxEvent.objects.create(
            event_type="animal.created",
            status=OutboxEvent.EventStatus.AWAITING_RESULT,
            payload={}, tenant=tenant,
        )
        with override_settings(HERRIOT_ENABLED=False):
            poll_outbox_event(event)
        event.refresh_from_db()
        # Статус не меняется — функция просто выходит
        assert event.status == OutboxEvent.EventStatus.AWAITING_RESULT
