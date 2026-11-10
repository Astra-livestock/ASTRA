
import pytest

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.integration.models import OutboxEvent, SyncConflictLog
from apps.integration.services import create_outbox_event, process_outbox_event


@pytest.mark.django_db
class TestOutboxEvent:
    def setup_method(self):
        self.tenant = TenantFactory()

    def test_create_outbox_event(self):
        event = create_outbox_event(
            tenant=self.tenant,
            event_type="vet_action.created",
            payload={"animal_id": "123", "action_type": "vaccination"},
        )
        assert event.status == "pending"
        assert event.attempts == 0
        assert event.payload == {"animal_id": "123", "action_type": "vaccination"}
        # ключ идемпотентности уникален для каждого события (T-M5)
        other = create_outbox_event(tenant=self.tenant, event_type="vet_action.created",
                                    payload={"animal_id": "123", "action_type": "vaccination"})
        assert event.idempotency_key and other.idempotency_key
        assert event.idempotency_key != other.idempotency_key

    def test_process_outbox_event_success_disabled(self):
        """HERRIOT_ENABLED=False — событие остаётся в очереди (копится), а не «отправлено»."""
        from django.test.utils import override_settings
        event = OutboxEvent.objects.create(
            event_type="weighing.created",
            payload={"weight": 45.5},
            tenant=self.tenant,
        )
        with override_settings(HERRIOT_ENABLED=False):
            process_outbox_event(event)
        event.refresh_from_db()
        assert event.status == "pending"
        assert event.sent_at is None

    def test_exponential_backoff(self):
        event = OutboxEvent.objects.create(
            event_type="test.event",
            payload={},
            tenant=self.tenant,
        )
        # Simulate retries
        event.schedule_retry()
        assert event.attempts == 1
        assert event.status == "failed"
        assert event.next_retry_at is not None

        for _ in range(event.max_attempts - 2):
            event.schedule_retry()
        assert event.status == "failed"

        event.schedule_retry()
        assert event.attempts == event.max_attempts == 8
        assert event.status == "dead_letter"

    def test_retry_schedule_survives_a_day_of_outage(self):
        """Сумма задержек до мёртвой очереди — больше суток (документация: ~1,5 сут)."""
        total = sum(OutboxEvent.RETRY_DELAYS[: OutboxEvent._meta.get_field("max_attempts").default - 1])
        assert 24 * 3600 < total < 48 * 3600

    def test_idempotency_key_unique(self):
        e1 = OutboxEvent.objects.create(
            event_type="test", payload={}, tenant=self.tenant,
        )
        e2 = OutboxEvent.objects.create(
            event_type="test", payload={}, tenant=self.tenant,
        )
        assert e1.idempotency_key != e2.idempotency_key


@pytest.mark.django_db
class TestOutboxAPI:
    def setup_method(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.tenant = TenantFactory()
        self.admin = UserFactory(role="admin", tenant=self.tenant)
        self.client.force_authenticate(user=self.admin)

    def test_list_outbox_events(self):
        OutboxEvent.objects.create(
            event_type="test", payload={"key": "value"}, tenant=self.tenant,
        )
        resp = self.client.get("/api/outbox/")
        assert resp.status_code == 200
        assert resp.json()["count"] == 1

    def test_readonly_for_support(self):
        support = UserFactory(role="support", tenant=self.tenant)
        self.client.force_authenticate(user=support)
        resp = self.client.get("/api/outbox/")
        assert resp.status_code == 200

    def test_viewer_cannot_access_outbox(self):
        viewer = UserFactory(role="viewer", tenant=self.tenant)
        self.client.force_authenticate(user=viewer)
        resp = self.client.get("/api/outbox/")
        assert resp.status_code == 403


@pytest.mark.django_db
class TestSyncConflictLog:
    def setup_method(self):
        self.tenant = TenantFactory()

    def test_create_conflict(self):
        import uuid
        conflict = SyncConflictLog.objects.create(
            entity_type="animal",
            entity_id=uuid.uuid4(),
            field="status",
            local_value="active",
            remote_value="culled",
            requires_operator=True,
            tenant=self.tenant,
        )
        assert conflict.resolved_at is None
        assert conflict.requires_operator is True
