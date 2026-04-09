"""
Contract-тесты HerriotAdapter (§3.4).
Проверяем: dispatch, idempotency, обработку ошибок, signals → outbox.
"""

from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.integration.models import OutboxEvent, SyncLog
from apps.integration.services import HerriotAdapter, process_outbox_event


@pytest.mark.django_db
class TestHerriotAdapterDispatch:
    """Проверяем, что send_event() диспетчеризует по event_type."""

    def setup_method(self):
        self.adapter = HerriotAdapter(base_url="https://test.herriot.example")

    @patch.object(HerriotAdapter, "register_animal")
    def test_dispatch_animal_created(self, mock_register):
        mock_register.return_value = {"success": True, "response": {}}
        event = MagicMock()
        event.event_type = "animal.created"
        event.payload = {"animal_id": "123"}
        event.idempotency_key = "key-1"

        result = self.adapter.send_event(event)
        mock_register.assert_called_once_with({"animal_id": "123"}, idempotency_key="key-1")
        assert result["success"]

    @patch.object(HerriotAdapter, "register_vet_event")
    def test_dispatch_vet_action(self, mock_register):
        mock_register.return_value = {"success": True, "response": {}}
        event = MagicMock()
        event.event_type = "vet_action.created"
        event.payload = {"action_type": "vaccination"}
        event.idempotency_key = "key-2"

        self.adapter.send_event(event)
        mock_register.assert_called_once()

    @patch.object(HerriotAdapter, "register_weighing")
    def test_dispatch_weighing(self, mock_register):
        mock_register.return_value = {"success": True, "response": {}}
        event = MagicMock()
        event.event_type = "weighing.created"
        event.payload = {"weight": "55.0"}
        event.idempotency_key = "key-3"

        self.adapter.send_event(event)
        mock_register.assert_called_once()

    @patch.object(HerriotAdapter, "register_transfer")
    def test_dispatch_transfer(self, mock_register):
        mock_register.return_value = {"success": True, "response": {}}
        event = MagicMock()
        event.event_type = "transfer.created"
        event.payload = {"to_group_id": "abc"}
        event.idempotency_key = "key-4"

        self.adapter.send_event(event)
        mock_register.assert_called_once()

    @patch.object(HerriotAdapter, "register_culling")
    def test_dispatch_culling(self, mock_register):
        mock_register.return_value = {"success": True, "response": {}}
        event = MagicMock()
        event.event_type = "culling.created"
        event.payload = {"reason": "age"}
        event.idempotency_key = "key-5"

        self.adapter.send_event(event)
        mock_register.assert_called_once()

    @patch.object(HerriotAdapter, "register_identifier")
    def test_dispatch_identifier(self, mock_register):
        mock_register.return_value = {"success": True, "response": {}}
        event = MagicMock()
        event.event_type = "identifier.created"
        event.payload = {"identifier_type": "rfid", "value": "RU123"}
        event.idempotency_key = "key-6"

        self.adapter.send_event(event)
        mock_register.assert_called_once()

    def test_unknown_event_type_skipped(self):
        event = MagicMock()
        event.event_type = "unknown.type"
        event.payload = {}
        event.idempotency_key = "key-7"

        result = self.adapter.send_event(event)
        assert result["success"]
        assert result["response"]["status"] == "skipped"


@pytest.mark.django_db
class TestHerriotAdapterHTTP:
    """Проверяем реальные HTTP-запросы через httpx mock."""

    def setup_method(self):
        self.adapter = HerriotAdapter(
            base_url="https://api.herriot.test",
            api_key="test-key-123",
            api_login="farm@test.ru",
            issuer_id="ISS-001",
        )

    def test_headers_contain_auth(self):
        headers = self.adapter._get_headers(idempotency_key="idem-1")
        assert headers["Authorization"] == "ApiKey test-key-123"
        assert headers["X-API-Login"] == "farm@test.ru"
        assert headers["X-Issuer-ID"] == "ISS-001"
        assert headers["X-Idempotency-Key"] == "idem-1"
        assert headers["Content-Type"] == "application/json"

    def test_headers_without_optional(self):
        adapter = HerriotAdapter(base_url="https://api.test", api_key="key")
        headers = adapter._get_headers()
        assert "X-Idempotency-Key" not in headers
        assert "X-API-Login" not in headers
        assert "X-Issuer-ID" not in headers

    @patch("httpx.Client")
    def test_request_success(self, MockClient):
        mock_response = MagicMock()
        mock_response.is_success = True
        mock_response.status_code = 200
        mock_response.content = b'{"id": "ext-1"}'
        mock_response.json.return_value = {"id": "ext-1"}

        mock_client = MagicMock()
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)
        mock_client.request.return_value = mock_response
        MockClient.return_value = mock_client

        result = self.adapter.register_animal({"name": "Бурёнка"}, idempotency_key="key-1")
        assert result["success"]
        assert result["status_code"] == 200
        assert result["response"]["id"] == "ext-1"

    @patch("httpx.Client")
    def test_request_api_error(self, MockClient):
        mock_response = MagicMock()
        mock_response.is_success = False
        mock_response.status_code = 422
        mock_response.content = b'{"error": "validation_failed"}'
        mock_response.json.return_value = {"error": "validation_failed"}

        mock_client = MagicMock()
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)
        mock_client.request.return_value = mock_response
        MockClient.return_value = mock_client

        result = self.adapter.register_animal({"name": "test"})
        assert not result["success"]
        assert result["status_code"] == 422

    @patch("httpx.Client")
    def test_request_timeout(self, MockClient):
        import httpx
        mock_client = MagicMock()
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)
        mock_client.request.side_effect = httpx.TimeoutException("connection timed out")
        MockClient.return_value = mock_client

        result = self.adapter._request("POST", "/api/v2/animals/register", {})
        assert not result["success"]
        assert result["status_code"] == 0
        assert "Timeout" in result["response"]["error"]


@pytest.mark.django_db
class TestProcessOutboxWithHerriot:
    """Интеграция: process_outbox_event → HerriotAdapter."""

    def setup_method(self):
        self.tenant = TenantFactory()

    @patch("apps.integration.services.HerriotAdapter")
    def test_enabled_success(self, MockAdapter):
        mock_instance = MockAdapter.return_value
        mock_instance.send_event.return_value = {
            "success": True,
            "response": {"external_id": "ext-1"},
        }

        event = OutboxEvent.objects.create(
            event_type="weighing.created",
            payload={"weight": "45.5"},
            tenant=self.tenant,
        )

        with self.settings(HERRIOT_ENABLED=True):
            process_outbox_event(event)

        event.refresh_from_db()
        assert event.status == "sent"
        assert SyncLog.objects.filter(tenant=self.tenant, system="herriot", status="ok").exists()

    @patch("apps.integration.services.HerriotAdapter")
    def test_enabled_failure_schedules_retry(self, MockAdapter):
        mock_instance = MockAdapter.return_value
        mock_instance.send_event.return_value = {
            "success": False,
            "status_code": 500,
            "response": {"error": "internal_error"},
        }

        event = OutboxEvent.objects.create(
            event_type="vet_action.created",
            payload={"action_type": "vaccination"},
            tenant=self.tenant,
        )

        with self.settings(HERRIOT_ENABLED=True):
            process_outbox_event(event)

        event.refresh_from_db()
        assert event.status == "failed"
        assert event.attempts == 1
        assert event.next_retry_at is not None

    def test_disabled_marks_skipped(self):
        event = OutboxEvent.objects.create(
            event_type="weighing.created",
            payload={"weight": "55"},
            tenant=self.tenant,
        )

        with self.settings(HERRIOT_ENABLED=False):
            process_outbox_event(event)

        event.refresh_from_db()
        assert event.status == "sent"
        log = SyncLog.objects.get(tenant=self.tenant)
        assert log.status == "skipped"

    def settings(self, **kwargs):
        from django.test.utils import override_settings
        return override_settings(**kwargs)


@pytest.mark.django_db
class TestOutboxSignals:
    """Проверяем, что post_save сигналы создают OutboxEvent."""

    def setup_method(self):
        self.tenant = TenantFactory()
        self.user = UserFactory(role="vet", tenant=self.tenant)

    def _create_animal(self):
        from apps.core.models import Animal, Breed, Species
        species = Species.objects.create(name="Овцы", code="sheep")
        breed = Breed.objects.create(name="Романовская", species=species)
        return Animal.objects.create(
            inventory_number="INV-001",
            name="Барашек",
            species=species,
            breed=breed,
            sex="male",
            date_of_birth=date(2024, 1, 15),
            tenant=self.tenant,
        )

    def test_weighing_creates_outbox(self):
        from apps.events.models import WeighingRecord
        animal = self._create_animal()
        initial_count = OutboxEvent.objects.count()

        WeighingRecord.objects.create(
            animal=animal,
            event_date=date(2025, 3, 1),
            weight=45.5,
            recorded_by=self.user,
            tenant=self.tenant,
        )

        assert OutboxEvent.objects.count() == initial_count + 1
        outbox = OutboxEvent.objects.latest("created_at")
        assert outbox.event_type == "weighing.created"
        assert outbox.payload["animal_id"] == str(animal.id)

    def test_transfer_creates_outbox(self):
        from apps.core.models import HousingGroup, Location
        from apps.events.models import TransferRecord
        animal = self._create_animal()
        loc = Location.objects.create(name="Ферма 1", tenant=self.tenant)
        group = HousingGroup.objects.create(
            name="Загон A", location=loc, species=animal.species, tenant=self.tenant,
        )
        initial_count = OutboxEvent.objects.count()

        TransferRecord.objects.create(
            animal=animal,
            event_date=date(2025, 3, 2),
            to_group=group,
            recorded_by=self.user,
            tenant=self.tenant,
        )

        assert OutboxEvent.objects.count() == initial_count + 1
        outbox = OutboxEvent.objects.latest("created_at")
        assert outbox.event_type == "transfer.created"

    def test_vet_action_creates_outbox(self):
        from apps.veterinary.models import VeterinaryAction
        animal = self._create_animal()
        initial_count = OutboxEvent.objects.count()

        VeterinaryAction.objects.create(
            animal=animal,
            event_date=date(2025, 3, 3),
            action_type="vaccination",
            recorded_by=self.user,
            tenant=self.tenant,
        )

        assert OutboxEvent.objects.count() == initial_count + 1
        outbox = OutboxEvent.objects.latest("created_at")
        assert outbox.event_type == "vet_action.created"

    def test_identifier_creates_outbox(self):
        from apps.core.models import AnimalIdentifier
        animal = self._create_animal()
        initial_count = OutboxEvent.objects.count()

        AnimalIdentifier.objects.create(
            animal=animal,
            identifier_type="rfid",
            value="RU-RFID-0001",
            applied_at=date(2025, 1, 1),
            tenant=self.tenant,
        )

        assert OutboxEvent.objects.count() == initial_count + 1
        outbox = OutboxEvent.objects.latest("created_at")
        assert outbox.event_type == "identifier.created"
        assert outbox.payload["identifier_type"] == "rfid"

    def test_culling_creates_outbox(self):
        from apps.events.models import CullingDecision
        animal = self._create_animal()
        initial_count = OutboxEvent.objects.count()

        CullingDecision.objects.create(
            animal=animal,
            event_date=date(2025, 4, 1),
            reason="age",
            recorded_by=self.user,
            tenant=self.tenant,
        )

        assert OutboxEvent.objects.count() == initial_count + 1
        outbox = OutboxEvent.objects.latest("created_at")
        assert outbox.event_type == "culling.created"
