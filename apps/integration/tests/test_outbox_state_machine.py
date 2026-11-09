"""
Тесты переходов состояний модели OutboxEvent.

Гарантируем, что mark_*-методы и schedule_*-методы корректно меняют поля
независимо от транспорта. Это контракт state-machine, на которое опирается
processor и admin-actions.
"""
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.tests.factories import TenantFactory
from apps.integration.models import OutboxEvent


@pytest.fixture
def tenant(db):
    return TenantFactory()


@pytest.fixture
def event(tenant):
    return OutboxEvent.objects.create(
        event_type="animal.created", payload={"x": 1}, tenant=tenant,
    )


@pytest.mark.django_db
class TestSubmitTransitions:
    def test_mark_submitted_sets_state_and_ttl(self, event):
        before = timezone.now()
        event.mark_submitted("APP-1")
        event.refresh_from_db()

        assert event.status == OutboxEvent.EventStatus.AWAITING_RESULT
        assert event.application_id == "APP-1"
        assert event.application_state == OutboxEvent.ApplicationState.ACCEPTED
        assert event.submitted_at >= before
        assert event.expires_at == event.submitted_at + timedelta(days=3)
        assert event.next_poll_at is not None
        assert event.error == ""

    def test_schedule_retry_increments_and_backoff(self, event):
        event.error = "first failure"
        event.schedule_retry()
        assert event.attempts == 1
        assert event.status == OutboxEvent.EventStatus.FAILED
        assert event.next_retry_at is not None

    def test_dead_letter_after_max_attempts(self, event):
        for _ in range(event.max_attempts):
            event.error = "fail"
            event.schedule_retry()
        assert event.status == OutboxEvent.EventStatus.DEAD_LETTER


@pytest.mark.django_db
class TestPollTransitions:
    def test_schedule_next_poll_uses_backoff(self, event):
        event.mark_submitted("APP-1")
        event.schedule_next_poll()
        first_at = event.next_poll_at
        event.schedule_next_poll()
        # Второй интервал должен быть >= первого (backoff растёт)
        assert event.next_poll_at >= first_at
        assert event.poll_attempts == 2

    def test_schedule_next_poll_past_ttl_marks_expired(self, event):
        event.mark_submitted("APP-1")
        # Заставляем expires_at почти сейчас
        event.expires_at = timezone.now() + timedelta(seconds=5)
        event.poll_attempts = 6  # backoff 30 мин > 5 сек
        event.save()
        event.schedule_next_poll()
        assert event.status == OutboxEvent.EventStatus.EXPIRED
        assert event.next_poll_at is None

    def test_mark_sent_finalizes(self, event):
        event.mark_submitted("APP-1")
        event.mark_sent(result={"data": "ok"})
        event.refresh_from_db()
        assert event.status == OutboxEvent.EventStatus.SENT
        assert event.application_state == OutboxEvent.ApplicationState.COMPLETED
        assert event.sent_at is not None
        assert event.next_poll_at is None
        assert event.result_payload == {"data": "ok"}

    def test_mark_rejected(self, event):
        event.mark_submitted("APP-1")
        event.mark_rejected("УНСМ занят", result={"errors": ["УНСМ занят"]})
        event.refresh_from_db()
        assert event.status == OutboxEvent.EventStatus.REJECTED
        assert event.application_state == OutboxEvent.ApplicationState.REJECTED
        assert event.error == "УНСМ занят"
        assert event.next_poll_at is None
