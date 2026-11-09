"""
Тесты reconciliation-потока (pull изменений из ВетИС).

Сценарии:
    - неизвестная сущность → 'unknown', без мутаций
    - одинаковый record_uuid → 'noop'
    - пустой локальный record_uuid + отличный от remote → 'updated' (первичная выдача)
    - непустой локальный record_uuid ≠ remote → 'conflict' + создание ReconciliationConflict
    - checkpoint двигается после успешного run'а
    - Celery-задача reconcile_vetis_changes не падает при отсутствии tenant'ов
"""
import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.tests.factories import TenantFactory
from apps.integration.models import (
    ReconciliationCheckpoint,
    ReconciliationConflict,
    SyncLog,
    VetisEntityRef,
)
from apps.integration.reconciliation import pull_changes
from apps.integration.transport.base import ChangeRecord
from apps.integration.transport.mock_client import MockVetisClient


@pytest.fixture(autouse=True)
def _reset_mock():
    MockVetisClient.reset()
    yield
    MockVetisClient.reset()


@pytest.fixture
def tenant(db):
    return TenantFactory()


def _make_ref(tenant, *, guid: str, record_uuid: str = "") -> VetisEntityRef:
    return VetisEntityRef.objects.create(
        tenant=tenant,
        service=VetisEntityRef.Service.HERRIOT,
        local_entity_type="animal",
        local_entity_id=uuid.uuid4(),
        entity_guid=guid,
        record_uuid=record_uuid,
    )


@pytest.mark.django_db
class TestPullChanges:
    def test_empty_changes_moves_checkpoint(self, tenant):
        client = MockVetisClient()
        summary = pull_changes(tenant, "animal", client=client)
        assert summary.fetched == 0
        cp = ReconciliationCheckpoint.objects.get(tenant=tenant, entity_type="animal")
        assert cp.last_synced_at is not None
        assert cp.last_success_at is not None
        assert cp.last_error == ""

    def test_unknown_entity_counted_as_unknown(self, tenant):
        client = MockVetisClient()
        MockVetisClient.inject_change("animal", ChangeRecord(
            entity_guid="ghost-guid", record_uuid="r-1",
            change_type="UPDATED",
            modified_at=timezone.now().isoformat(),
            payload={},
        ))
        summary = pull_changes(tenant, "animal", client=client)
        assert summary.fetched == 1
        assert summary.unknown == 1
        assert ReconciliationConflict.objects.count() == 0

    def test_matching_record_uuid_is_noop(self, tenant):
        ref = _make_ref(tenant, guid="g-1", record_uuid="same-r")
        MockVetisClient.inject_change("animal", ChangeRecord(
            entity_guid="g-1", record_uuid="same-r",
            change_type="UPDATED",
            modified_at=timezone.now().isoformat(),
            payload={},
        ))
        summary = pull_changes(tenant, "animal", client=MockVetisClient())
        assert summary.noop == 1
        assert summary.conflicts == 0
        ref.refresh_from_db()
        assert ref.record_uuid == "same-r"

    def test_empty_local_uuid_updates_without_conflict(self, tenant):
        ref = _make_ref(tenant, guid="g-2", record_uuid="")
        MockVetisClient.inject_change("animal", ChangeRecord(
            entity_guid="g-2", record_uuid="remote-r",
            change_type="UPDATED",
            modified_at=timezone.now().isoformat(),
            payload={"name": "new"},
        ))
        summary = pull_changes(tenant, "animal", client=MockVetisClient())
        assert summary.updated == 1
        assert summary.conflicts == 0
        ref.refresh_from_db()
        assert ref.record_uuid == "remote-r"

    def test_divergent_record_uuid_creates_conflict(self, tenant):
        ref = _make_ref(tenant, guid="g-3", record_uuid="local-r")
        MockVetisClient.inject_change("animal", ChangeRecord(
            entity_guid="g-3", record_uuid="remote-r",
            change_type="UPDATED",
            modified_at=timezone.now().isoformat(),
            payload={"name": "new"},
        ))
        summary = pull_changes(tenant, "animal", client=MockVetisClient())
        assert summary.conflicts == 1
        conflict = ReconciliationConflict.objects.get()
        assert conflict.local_record_uuid == "local-r"
        assert conflict.remote_record_uuid == "remote-r"
        assert conflict.status == ReconciliationConflict.Status.OPEN
        ref.refresh_from_db()
        # remote выиграл — ref обновлён, но конфликт зарегистрирован
        assert ref.record_uuid == "remote-r"

    def test_window_filter_respects_since(self, tenant):
        """Записи старше checkpoint.last_synced_at не должны учитываться."""
        _make_ref(tenant, guid="g-old", record_uuid="")
        _make_ref(tenant, guid="g-new", record_uuid="")

        cp = ReconciliationCheckpoint.objects.create(
            tenant=tenant, entity_type="animal",
            last_synced_at=timezone.now() - timedelta(minutes=5),
        )
        now = timezone.now()

        MockVetisClient.inject_change("animal", ChangeRecord(
            entity_guid="g-old", record_uuid="r-old",
            change_type="UPDATED",
            modified_at=(now - timedelta(hours=2)).isoformat(),  # до окна
            payload={},
        ))
        MockVetisClient.inject_change("animal", ChangeRecord(
            entity_guid="g-new", record_uuid="r-new",
            change_type="UPDATED",
            modified_at=now.isoformat(),
            payload={},
        ))
        summary = pull_changes(tenant, "animal", client=MockVetisClient(), now=now)
        assert summary.fetched == 1
        assert summary.updated == 1

    def test_writes_synclog(self, tenant):
        pull_changes(tenant, "animal", client=MockVetisClient())
        log = SyncLog.objects.filter(operation="GetChanges.animal").first()
        assert log is not None
        assert log.status == "ok"


@pytest.mark.django_db
class TestReconcileTask:
    def test_empty_system_is_noop(self, tenant):
        from apps.integration.tasks import reconcile_vetis_changes
        # нет VetisEntityRef → нет активных tenant'ов → нулевые итоги
        totals = reconcile_vetis_changes()
        assert totals == {"fetched": 0, "updated": 0, "conflicts": 0, "unknown": 0}

    def test_task_iterates_active_tenants(self, tenant):
        _make_ref(tenant, guid="g-task", record_uuid="")
        MockVetisClient.inject_change("animal", ChangeRecord(
            entity_guid="g-task", record_uuid="task-r",
            change_type="UPDATED",
            modified_at=timezone.now().isoformat(),
            payload={},
        ))
        # Подменяем фабрику клиента, чтобы task использовал MockVetisClient
        from apps.integration import reconciliation as rec_mod
        original_factory = rec_mod.get_vetis_client
        rec_mod.get_vetis_client = lambda: MockVetisClient()
        try:
            from apps.integration.tasks import reconcile_vetis_changes
            totals = reconcile_vetis_changes()
            assert totals["updated"] == 1
        finally:
            rec_mod.get_vetis_client = original_factory
