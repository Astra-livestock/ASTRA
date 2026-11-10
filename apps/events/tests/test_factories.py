"""Фабрики (T-L2) создают согласованные по хозяйству записи."""
import pytest

from apps.events.tests.factories import CullingDecisionFactory, TransferRecordFactory, WeighingRecordFactory
from apps.integration.tests.factories import OutboxEventFactory
from apps.veterinary.tests.factories import VeterinaryActionFactory, VetScheduleFactory


@pytest.mark.django_db
@pytest.mark.parametrize("factory_cls", [
    WeighingRecordFactory, TransferRecordFactory, CullingDecisionFactory, VeterinaryActionFactory,
    VetScheduleFactory,
])
def test_factory_builds_single_tenant_record(factory_cls):
    obj = factory_cls()
    tenants = {obj.tenant_id, obj.animal.tenant_id}
    for name in ("recorded_by", "to_group"):
        related = getattr(obj, name, None)
        if related is not None:
            tenants.add(related.tenant_id)
    assert len(tenants) == 1


@pytest.mark.django_db
def test_outbox_factory_and_admin_api_fixture(admin_api, admin_user):
    event = OutboxEventFactory(tenant=admin_user.tenant)
    assert event.status == "pending"
    resp = admin_api.get("/api/outbox/")
    assert resp.status_code == 200
    body = resp.json()
    rows = body["results"] if isinstance(body, dict) else body
    assert [r["id"] for r in rows] == [str(event.pk)]
