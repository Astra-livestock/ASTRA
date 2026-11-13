"""
Celery-задачи обмена с ВетИС: отправка и опрос (выключенная интеграция,
аренда события, бюджет запуска, сбой обработки), обновление справочников и
уведомление администраторов о проблемных событиях.
"""
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import pytest
from django.utils import timezone

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.integration import tasks
from apps.integration.models import OutboxEvent
from apps.integration.tests.factories import OutboxEventFactory
from apps.notifications.models import Notification

pytestmark = pytest.mark.django_db
S = OutboxEvent.EventStatus


@pytest.fixture
def enabled(settings):
    settings.HERRIOT_ENABLED = True


class TestOutboxRetry:
    def test_disabled_only_reports_queue(self, settings):
        settings.HERRIOT_ENABLED = False
        OutboxEventFactory(status=S.PENDING)
        assert tasks.outbox_retry() == 0
        assert tasks.outbox_poll_results() == 0

    def test_processes_and_survives_failures(self, enabled):
        ok, bad = OutboxEventFactory(status=S.PENDING), OutboxEventFactory(status=S.FAILED)
        calls = []

        def process(event):
            calls.append(event.id)
            if event.id == bad.id:
                raise RuntimeError("vetis down")

        with mock.patch("apps.integration.services.process_outbox_event", side_effect=process):
            assert tasks.outbox_retry() == 1
        assert set(calls) == {ok.id, bad.id}

    def test_claimed_and_budget(self, enabled):
        OutboxEventFactory(status=S.PENDING)
        OutboxEventFactory(status=S.PENDING)
        with mock.patch.object(tasks, "_claim", return_value=False), \
                mock.patch("apps.integration.services.process_outbox_event") as process:
            assert tasks.outbox_retry() == 0
        process.assert_not_called()
        with mock.patch.object(tasks, "_out_of_budget", return_value=True), \
                mock.patch("apps.integration.services.process_outbox_event") as process:
            assert tasks.outbox_retry() == 0


class TestOutboxPoll:
    def test_polls_ready_events(self, enabled):
        ready = OutboxEventFactory(status=S.AWAITING_RESULT, submitted_at=timezone.now())
        OutboxEventFactory(status=S.AWAITING_RESULT, next_poll_at=timezone.now() + timedelta(hours=1))
        failing = OutboxEventFactory(status=S.AWAITING_RESULT, submitted_at=timezone.now())

        def poll(event):
            if event.id == failing.id:
                raise RuntimeError("timeout")

        with mock.patch("apps.integration.services.poll_outbox_event", side_effect=poll) as poller:
            assert tasks.outbox_poll_results() == 1
        assert ready.id in [c.args[0].id for c in poller.call_args_list]

    def test_claimed_and_budget(self, enabled):
        OutboxEventFactory(status=S.AWAITING_RESULT)
        with mock.patch.object(tasks, "_claim", return_value=False), \
                mock.patch("apps.integration.services.poll_outbox_event") as poller:
            assert tasks.outbox_poll_results() == 0
        with mock.patch.object(tasks, "_out_of_budget", return_value=True):
            assert tasks.outbox_poll_results() == 0
        poller.assert_not_called()

    def test_budget_helper(self):
        assert not tasks._out_of_budget(timezone.now())
        assert tasks._out_of_budget(timezone.now() - timedelta(seconds=tasks.RUN_BUDGET_SECONDS + 1))


class TestDictionaries:
    def test_partial_and_total_failure(self):
        result = SimpleNamespace(fetched=3, created=2, updated=1)
        with mock.patch("apps.integration.dictionaries.refresh_all_dictionaries", return_value=[result]):
            summary = tasks.refresh_vetis_dictionaries()
        assert summary["dicts"] == 1 and summary["failed"] >= 0
        with mock.patch("apps.integration.dictionaries.refresh_all_dictionaries", return_value=[]), \
                pytest.raises(RuntimeError):
            tasks.refresh_vetis_dictionaries()


class TestDeadLetterNotify:
    def test_nothing_new(self):
        OutboxEventFactory(status=S.SENT)
        assert tasks.dead_letter_notify() == 0

    def test_notifies_admins_once(self):
        tenant = TenantFactory()
        admin = UserFactory(tenant=tenant, role="admin")
        for status in (S.DEAD_LETTER, S.REJECTED):
            OutboxEventFactory(tenant=tenant, status=status)
        OutboxEventFactory(status=S.MANUAL)  # хозяйство без администратора
        assert tasks.dead_letter_notify() == 2
        note = Notification.objects.filter(user=admin, title="Проблемы обмена с ВетИС").get()
        assert "не отправлено: 1" in note.message and "отклонено ВетИС: 1" in note.message
        assert tasks.dead_letter_notify() == 0

    def test_delivery_failure_keeps_events_fresh(self):
        tenant = TenantFactory()
        UserFactory(tenant=tenant, role="admin")
        event = OutboxEventFactory(tenant=tenant, status=S.EXPIRED)
        with mock.patch("apps.notifications.services.create_notification", side_effect=RuntimeError("smtp")):
            assert tasks.dead_letter_notify() == 0
        event.refresh_from_db()
        assert event.notified_at is None
