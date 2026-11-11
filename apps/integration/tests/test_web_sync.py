"""
Страницы «Синхронизация» (.full-review T-H7): очередь ВетИС, повтор, ручное
закрытие, решения по конфликтам — права, хозяйство, результат.
"""
import uuid

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.integration.models import OutboxEvent, ReconciliationConflict, SyncConflictLog
from apps.integration.tests.factories import OutboxEventFactory


def _client(user):
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def admin():
    return UserFactory(role="admin")


@pytest.mark.django_db
class TestOutboxPage:
    def test_filters_show_only_own_tenant(self, admin):
        mine = OutboxEventFactory(tenant=admin.tenant)
        mine.mark_dead_letter("нет связи")
        OutboxEventFactory().mark_dead_letter("чужое")
        queued = OutboxEventFactory(tenant=admin.tenant)
        client = _client(admin)

        problems = client.get(reverse("outbox_list") + "?filter=problems")
        assert problems.status_code == 200
        assert [e.pk for e in problems.context["events"]] == [mine.pk]
        queue = client.get(reverse("outbox_list") + "?filter=queue")
        assert [e.pk for e in queue.context["events"]] == [queued.pk]

    def test_support_reads_but_viewer_cannot(self, admin):
        support = UserFactory(role="support", tenant=admin.tenant)
        viewer = UserFactory(role="viewer", tenant=admin.tenant)
        assert _client(support).get(reverse("outbox_list")).status_code == 200
        assert _client(viewer).get(reverse("outbox_list")).status_code in (302, 403)

    def test_retry_returns_event_to_queue(self, admin):
        event = OutboxEventFactory(tenant=admin.tenant)
        event.mark_dead_letter("нет связи")
        resp = _client(admin).post(reverse("outbox_retry", args=[event.pk]))
        assert resp.status_code == 302
        event.refresh_from_db()
        assert event.status == OutboxEvent.EventStatus.PENDING

    def test_support_cannot_retry(self, admin):
        event = OutboxEventFactory(tenant=admin.tenant)
        event.mark_dead_letter("нет связи")
        _client(UserFactory(role="support", tenant=admin.tenant)).post(reverse("outbox_retry", args=[event.pk]))
        event.refresh_from_db()
        assert event.status == OutboxEvent.EventStatus.DEAD_LETTER

    def test_foreign_event_is_404(self, admin):
        foreign = OutboxEventFactory()
        foreign.mark_dead_letter("x")
        assert _client(admin).post(reverse("outbox_retry", args=[foreign.pk])).status_code == 404

    def test_manual_event_closed_with_note(self, admin):
        event = OutboxEventFactory(tenant=admin.tenant)
        event.mark_manual("коррекция уже переданного события")
        _client(admin).post(reverse("outbox_resolve_manual", args=[event.pk]), {"note": "внесено в ЛК"})
        event.refresh_from_db()
        assert event.status == OutboxEvent.EventStatus.SENT
        assert event.result_payload["note"] == "внесено в ЛК"
        assert event.result_payload["resolved_manually_by"] == str(admin.pk)


@pytest.mark.django_db
class TestConflicts:
    def test_reconciliation_decision(self, admin):
        conflict = ReconciliationConflict.objects.create(
            tenant=admin.tenant, entity_type="animal", entity_guid="g-1", remote_payload={"name": "x"},
        )
        _client(admin).post(reverse("reconciliation_resolve", args=[conflict.pk]),
                            {"status": "resolved_remote", "note": "принята версия ВетИС"})
        conflict.refresh_from_db()
        assert (conflict.status, conflict.resolution_note, conflict.resolved_by_id) == (
            "resolved_remote", "принята версия ВетИС", admin.pk)

    def test_reconciliation_rejects_unknown_decision(self, admin):
        conflict = ReconciliationConflict.objects.create(tenant=admin.tenant, entity_type="animal",
                                                         entity_guid="g-2")
        _client(admin).post(reverse("reconciliation_resolve", args=[conflict.pk]), {"status": "open"})
        conflict.refresh_from_db()
        assert conflict.status == ReconciliationConflict.Status.OPEN and conflict.resolved_at is None

    def test_sync_conflict_log_resolve(self, admin):
        conflict = SyncConflictLog.objects.create(
            tenant=admin.tenant, entity_type="animal", entity_id=uuid.uuid4(),
            local_value={"a": 1}, remote_value={"a": 2},
        )
        client = _client(admin)
        assert client.get(reverse("conflict_list")).status_code == 200
        client.post(reverse("conflict_resolve", args=[conflict.pk]), {"resolution": "remote"})
        conflict.refresh_from_db()
        assert conflict.resolution == "remote" and conflict.resolved_by_id == admin.pk
