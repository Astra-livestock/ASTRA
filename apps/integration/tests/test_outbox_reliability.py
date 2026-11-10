"""
Надёжность обмена с ВетИС (.full-review: Q-C2, Q-C3, Q-H8, Q-H9, A-H2, P-H1, T-H1, D-C1).
"""
from datetime import date

import pytest
from django.db import OperationalError
from django.test import Client, override_settings
from rest_framework.test import APIClient

from apps.accounts.tests.factories import UserFactory
from apps.core.tests.factories import AnimalFactory
from apps.events.models import WeighingRecord
from apps.integration.models import OutboxEvent
from apps.integration.services import OutboxRetryError, VetisOutboxProcessor, retry_outbox_event
from apps.integration.transport.base import PollResult
from apps.integration.transport.mock_client import MockVetisClient

S = OutboxEvent.EventStatus


@pytest.fixture(autouse=True)
def _reset_mock():
    MockVetisClient.reset()
    yield
    MockVetisClient.reset()


@pytest.fixture
def admin_api():
    user = UserFactory(role="admin")
    client = APIClient()
    client.force_authenticate(user=user)
    return user, client


def _weighing(user, animal=None, weight=40):
    animal = animal or AnimalFactory(tenant=user.tenant)
    return WeighingRecord.objects.create(
        animal=animal, event_date=date.today(), weight=weight, tenant=user.tenant, recorded_by=user,
    )


def _outbox_for(obj, entity_type="weighing"):
    return OutboxEvent.objects.filter(entity_type=entity_type, entity_id=obj.pk).order_by("-created_at").first()


@pytest.mark.django_db
class TestSignals:
    def test_mapper_error_becomes_visible_dead_letter(self, admin_api, monkeypatch):
        from apps.integration import signals

        def broken(instance):
            raise ValueError("нет обязательного поля")

        monkeypatch.setattr(signals, "map_weighing_to_herriot", broken)
        user, _ = admin_api
        weighing = _weighing(user)
        event = _outbox_for(weighing)
        assert event is not None and event.status == S.DEAD_LETTER
        assert "нет обязательного поля" in event.error

    def test_db_error_in_outbox_rolls_back_domain_event(self, admin_api, monkeypatch):
        from apps.integration import services

        def db_down(**kwargs):
            raise OperationalError("connection lost")

        user, client = admin_api
        animal = AnimalFactory(tenant=user.tenant)
        monkeypatch.setattr(services, "create_outbox_event", db_down)
        before = WeighingRecord.objects.count()
        with pytest.raises(OperationalError):
            client.post("/api/weighings/", {
                "animal": str(animal.id), "event_date": str(date.today()), "weight": "40",
            }, format="json")
        assert WeighingRecord.objects.count() == before

    def test_correction_before_send_updates_pending_payload(self, admin_api):
        user, client = admin_api
        original = _weighing(user, weight=40)
        resp = client.post(f"/api/weighings/{original.id}/correct/", {"weight": "44"}, format="json")
        assert resp.status_code == 201
        assert OutboxEvent.objects.filter(event_type__startswith="weighing").count() == 1
        event = OutboxEvent.objects.get(event_type="weighing.created")
        assert str(event.entity_id) == resp.json()["id"]
        assert float(event.payload.get("weight_kg") or event.payload.get("weight")) == 44.0

    def test_cancel_before_send_closes_pending_event(self, admin_api):
        user, client = admin_api
        original = _weighing(user)
        client.post(f"/api/weighings/{original.id}/cancel/", {"reason_code": "error"}, format="json")
        assert _outbox_for(original).status == S.CANCELLED
        assert not OutboxEvent.objects.filter(event_type="weighing.cancelled").exists()

    def test_correction_after_send_requires_operator(self, admin_api):
        user, client = admin_api
        original = _weighing(user)
        OutboxEvent.objects.filter(pk=_outbox_for(original).pk).update(status=S.SENT, application_id="app-1")
        resp = client.post(f"/api/weighings/{original.id}/cancel/", {"reason_code": "error"}, format="json")
        manual = OutboxEvent.objects.get(event_type="weighing.cancelled")
        assert manual.status == S.MANUAL
        assert manual.payload["original_application_id"] == "app-1"
        assert str(manual.entity_id) == resp.json()["id"]
        assert not OutboxEvent.objects.filter(event_type="weighing.created", status=S.PENDING).exists()


@pytest.mark.django_db
class TestProcessing:
    def test_disabled_integration_keeps_events_queued(self, admin_api):
        from apps.integration.tasks import outbox_retry

        user, _ = admin_api
        weighing = _weighing(user)
        with override_settings(HERRIOT_ENABLED=False):
            assert outbox_retry() == 0
        assert _outbox_for(weighing).status == S.PENDING

    @override_settings(HERRIOT_ENABLED=True)
    def test_transient_build_error_is_retried_not_dead(self, admin_api, monkeypatch):
        from apps.integration.operations import get_operation

        user, _ = admin_api
        event = _outbox_for(_weighing(user))
        spec = get_operation("weighing.created")

        def flaky(payload):
            raise OperationalError("db restarting")

        monkeypatch.setattr(type(spec), "build_body", lambda self, payload: flaky(payload))
        VetisOutboxProcessor(client=MockVetisClient()).submit_event(event)
        event.refresh_from_db()
        assert event.status == S.FAILED
        assert event.next_retry_at is not None

    @override_settings(HERRIOT_ENABLED=True, VETIS_ENV="t2")
    def test_empty_dictionary_in_t2_is_retried(self, admin_api):
        from apps.integration.models import VetisDictionaryEntry

        VetisDictionaryEntry.objects.all().delete()
        user, _ = admin_api
        animal = AnimalFactory(tenant=user.tenant)
        event = _outbox_for(animal, "animal")
        VetisOutboxProcessor(client=MockVetisClient()).submit_event(event)
        event.refresh_from_db()
        assert event.status == S.FAILED
        assert "не загружен" in event.error

    def test_on_complete_failure_is_manual_and_can_be_reapplied(self, admin_api, monkeypatch):
        from apps.integration.operations import get_operation

        user, _ = admin_api
        animal = AnimalFactory(tenant=user.tenant)
        event = _outbox_for(animal, "animal")
        event.mark_submitted("app-42")
        spec = get_operation("animal.created")
        calls = {"n": 0}
        real = spec.on_complete

        def flaky(ev, result):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("deadlock")
            return real(ev, result)

        monkeypatch.setattr(type(spec), "on_complete", property(lambda self: flaky))
        done = PollResult(state="COMPLETED", is_terminal=True,
                          result_data_xml="<animal><guid>g-1</guid><uuid>u-1</uuid></animal>")
        processor = VetisOutboxProcessor(client=MockVetisClient())
        processor._apply_on_complete(event, spec, done)
        event.refresh_from_db()
        assert event.status == S.MANUAL
        event.result_payload = {**event.result_payload, "data_xml": done.result_data_xml}
        event.save(update_fields=["result_payload"])

        assert retry_outbox_event(event) == "ответ ВетИС сохранён"
        event.refresh_from_db()
        assert event.status == S.SENT

    def test_rejected_retry_uses_new_transaction_id(self, admin_api):
        user, _ = admin_api
        event = _outbox_for(_weighing(user))
        old_key = event.idempotency_key
        event.mark_rejected("duplicate")
        retry_outbox_event(event)
        event.refresh_from_db()
        assert event.status == S.PENDING and event.idempotency_key != old_key

    def test_manual_correction_cannot_be_auto_retried(self, admin_api):
        user, _ = admin_api
        event = _outbox_for(_weighing(user))
        event.mark_manual("внести вручную")
        with pytest.raises(OutboxRetryError):
            retry_outbox_event(event)

    def test_lease_prevents_double_processing(self, admin_api):
        from django.utils import timezone

        from apps.integration.tasks import _claim, _ready_filter

        user, _ = admin_api
        event = _outbox_for(_weighing(user))
        ready = OutboxEvent.objects.filter(pk=event.pk, status=S.PENDING).filter(_ready_filter(timezone.now()))
        assert _claim(ready, "next_retry_at") is True
        again = OutboxEvent.objects.filter(pk=event.pk, status=S.PENDING).filter(_ready_filter(timezone.now()))
        assert _claim(again, "next_retry_at") is False


@pytest.mark.django_db
def test_outbox_page_and_retry_button():
    admin = UserFactory(role="admin")
    event = _outbox_for(_weighing(admin))
    event.status = S.DEAD_LETTER
    event.error = "boom"
    event.save()
    web = Client()
    web.force_login(admin)
    page = web.get("/sync/outbox/")
    assert page.status_code == 200 and "boom" in page.content.decode()
    web.post(f"/sync/outbox/{event.pk}/retry/")
    event.refresh_from_db()
    assert event.status == S.PENDING


@pytest.mark.django_db
def test_outbox_page_is_tenant_scoped():
    owner = UserFactory(role="admin")
    stranger = UserFactory(role="admin")
    event = _outbox_for(_weighing(owner))
    event.mark_manual("secret-reason")
    web = Client()
    web.force_login(stranger)
    assert "secret-reason" not in web.get("/sync/outbox/").content.decode()
    assert web.post(f"/sync/outbox/{event.pk}/retry/").status_code == 404


def test_system_check_warns_about_mock_in_production():
    from apps.integration.checks import vetis_mock_in_production

    with override_settings(DEBUG=False, VETIS_ENV="mock", HERRIOT_ENABLED=True):
        assert [w.id for w in vetis_mock_in_production(None)] == ["integration.W001"]
    with override_settings(DEBUG=False, VETIS_ENV="prod", HERRIOT_ENABLED=True):
        assert vetis_mock_in_production(None) == []


@pytest.mark.django_db
class TestCardChangesReachVetis:
    def _register(self, obj, entity_type):
        from apps.integration.models import VetisEntityRef

        VetisEntityRef.objects.create(local_entity_type=entity_type, local_entity_id=obj.pk,
                                      entity_guid="g-1", record_uuid="u-1", tenant=obj.tenant)

    def test_name_change_of_registered_animal_queues_update(self, admin_api):
        user, _ = admin_api
        animal = AnimalFactory(tenant=user.tenant)
        self._register(animal, "animal")
        animal.name = "Новая кличка"
        animal.save()
        ev = OutboxEvent.objects.get(event_type="animal.updated")
        assert ev.status == S.PENDING and ev.payload["record_uuid"] == "u-1"

    def test_unsupported_change_requires_operator(self, admin_api):
        user, _ = admin_api
        animal = AnimalFactory(tenant=user.tenant)
        self._register(animal, "animal")
        animal.sex = "male" if animal.sex == "female" else "female"
        animal.save()
        assert OutboxEvent.objects.get(event_type="animal.updated").status == S.MANUAL

    def test_unregistered_animal_change_is_ignored(self, admin_api):
        user, _ = admin_api
        animal = AnimalFactory(tenant=user.tenant)
        animal.name = "x"
        animal.save()
        assert not OutboxEvent.objects.filter(event_type="animal.updated").exists()

    def test_identifier_removal_is_flagged(self, admin_api):
        from apps.core.models import AnimalIdentifier

        user, _ = admin_api
        ident = AnimalIdentifier.objects.create(
            animal=AnimalFactory(tenant=user.tenant), identifier_type="ear_tag", value="T-1",
            applied_at=date.today(), tenant=user.tenant,
        )
        self._register(ident, "identifier")
        ident.is_active = False
        ident.save(update_fields=["is_active"])
        assert OutboxEvent.objects.get(event_type="identifier.removed").status == S.MANUAL


@pytest.mark.django_db
def test_builder_never_sends_local_uuid_as_guid():
    """1A M-9: внутренний UUID группы не уходит в ВетИС как GUID."""
    from apps.core.tests.factories import HousingGroupFactory
    from apps.integration.models import VetisEntityRef
    from apps.integration.operations import get_operation

    user = UserFactory(role="admin")
    group = HousingGroupFactory(tenant=user.tenant)
    animal = AnimalFactory(tenant=user.tenant)
    payload = {"event_id": "e-1", "animal_id": str(animal.id), "animal_inv": animal.inventory_number,
               "from_group_id": None, "to_group_id": str(group.id), "event_date": str(date.today())}
    body = get_operation("transfer.created").build_body(payload)
    assert str(group.id) not in body and "toGroupGuid" not in body

    VetisEntityRef.objects.create(local_entity_type="group", local_entity_id=group.id,
                                  entity_guid="grp-guid-1", tenant=user.tenant)
    assert "<hrt:toGroupGuid>grp-guid-1</hrt:toGroupGuid>" in get_operation("transfer.created").build_body(payload)


def test_builder_rejects_payload_missing_contract_fields():
    """Контракт строгий: без weight_kg взвешивание не строится (вместо угадывания ключей)."""
    from pydantic import ValidationError

    from apps.integration.operations import get_operation

    with pytest.raises(ValidationError):
        get_operation("weighing.created").build_body({"animal_id": "a", "event_date": "2026-01-01", "weight": "5"})
