"""
Интеграция ВетИС, оставшиеся ветки: админка и команда повтора, системные
проверки, справочники на T2/prod, реестр операций, обработка ответов и ошибок
опроса, сигналы коррекций, API и страницы.
"""
import io
import uuid
from datetime import UTC, date, datetime, timedelta
from unittest import mock

import pytest
from django.contrib.admin.sites import site
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.management import CommandError, call_command
from django.test import Client
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.tests.factories import AnimalFactory
from apps.events.tests.factories import WeighingRecordFactory
from apps.integration import checks, reconciliation, services, signals
from apps.integration.dictionaries import service as dict_service
from apps.integration.mappers.herriot import _HerriotBase
from apps.integration.models import (
    OutboxEvent,
    ReconciliationCheckpoint,
    ReconciliationConflict,
    SyncConflictLog,
    SyncLog,
    VetisDictionaryEntry,
    VetisEntityRef,
)
from apps.integration.operations import base as op_base
from apps.integration.operations import herriot
from apps.integration.tests.factories import OutboxEventFactory
from apps.integration.transport.base import PollResult
from apps.integration.transport.exceptions import VetisFault, VetisTTLExpired

S = OutboxEvent.EventStatus
NOW = datetime(2026, 2, 3, 4, 5, tzinfo=UTC)


@pytest.mark.django_db
class TestAdminAndCommands:
    def test_admin_retry_action(self, rf):
        model_admin = site._registry[OutboxEvent]
        request = rf.post("/")
        request.user = UserFactory(role="admin")
        request.session = {}
        request._messages = FallbackStorage(request)
        dead, sent = OutboxEventFactory(status=S.DEAD_LETTER), OutboxEventFactory(status=S.SENT)
        model_admin.retry_selected(request, OutboxEvent.objects.filter(pk__in=[dead.pk, sent.pk]))
        texts = [str(m) for m in request._messages]
        assert any("Повторено: 1" in t for t in texts) and len(texts) == 2

    def test_vetis_retry_command(self):
        tenant = TenantFactory()
        dead = OutboxEventFactory(tenant=tenant, status=S.DEAD_LETTER)
        manual = OutboxEventFactory(tenant=tenant, status=S.MANUAL)
        with pytest.raises(CommandError):
            call_command("vetis_retry")
        out = io.StringIO()
        call_command("vetis_retry", "--status", "dead_letter", "--tenant", str(tenant.id), "--dry-run", stdout=out)
        assert "будет повторено" in out.getvalue()
        out = io.StringIO()
        call_command("vetis_retry", "--id", str(dead.id), "--id", str(manual.id), stdout=out)
        assert "Готово: 1" in out.getvalue() and "пропущено" in out.getvalue()

    def test_refresh_dictionaries_on_t2_is_not_implemented(self, settings):
        settings.VETIS_ENV = "t2"
        settings.VETIS_BASE_URL = "https://api2.vetrf.ru:8002/"
        client = dict_service.get_dictionary_client()
        assert isinstance(client, dict_service.SoapDictionaryClient) and client.base_url.endswith("8002")
        with pytest.raises(CommandError):
            call_command("refresh_vetis_dictionaries", "--dict", VetisDictionaryEntry.DictName.choices[0][0])
        assert dict_service.refresh_all_dictionaries(client=client) == []
        broken = mock.Mock(fetch=mock.Mock(side_effect=RuntimeError("bad xml")))
        assert dict_service.refresh_all_dictionaries(client=broken) == []


class TestChecks:
    def test_debug_and_t2_url(self, settings):
        settings.DEBUG = True
        assert checks.vetis_mock_in_production(None) == []
        settings.VETIS_ENV, settings.VETIS_BASE_URL = "t2", "https://api.vetrf.ru/x"
        assert checks.vetis_url_matches_env(None)[0].id == "integration.W003"


class TestOperationsRegistry:
    def test_registry_rules(self):
        spec = op_base.OperationSpec(event_type="test.op", operation_code="X.1")
        with pytest.raises(NotImplementedError):
            spec.build_body({})
        try:
            assert op_base.register_operation(spec) is spec
            assert op_base.register_operation(op_base.OperationSpec("test.op", "X.1")) is spec
            with pytest.raises(ValueError):
                op_base.register_operation(op_base.OperationSpec("test.op", "X.2"))
            assert "test.op" in op_base.all_operations()
        finally:
            op_base._REGISTRY.pop("test.op", None)

    def test_mapper_iso(self):
        assert _HerriotBase._date_to_iso(None) is None
        assert _HerriotBase._date_to_iso(NOW) == "2026-02-03"
        with pytest.raises(ValueError):
            _HerriotBase._date_to_iso(42)


def entry(dict_name, code, name, guid):
    return VetisDictionaryEntry.objects.create(dict_name=dict_name, code=code, name=name, guid=guid)


@pytest.mark.django_db
class TestHerriotOperations:
    def test_dictionary_resolution_fallbacks(self, settings):
        species = VetisDictionaryEntry.DictName.SPECIES
        entry(species, "cattle", "Крупный рогатый скот", "G-CATTLE")
        assert herriot._resolve_dict(species, "крупный рогатый скот") == "G-CATTLE"
        assert herriot._resolve_dict(species, "cattle_beef") == "G-CATTLE"
        assert herriot._resolve_dict(species, "llama", strict=False) is None
        unit = VetisDictionaryEntry.DictName.UNIT
        settings.VETIS_ENV = "t2"
        with pytest.raises(op_base.DictionaryNotReadyError):
            herriot._resolve_dict(unit, "kg")

    def test_builders(self):
        assert "ModifyAnimalRegistrationRequest" in herriot._build_modify_animal({"animal_id": "a1", "name": "Зорька"})
        identifier = herriot._build_register_identifier(
            {"animal_id": "a1", "identifier_type": "rfid", "value": "643", "applied_at": "2026-01-01"})
        assert "RegisterAnimalIdentificationMeansRequest" in identifier
        vet = herriot._build_register_vet_event({"event_id": str(uuid.uuid4()), "animal_id": str(uuid.uuid4()), "animal_inv": "INV-1",
                                                 "action_type": "vaccination", "event_date": "2026-01-01"})
        assert "RegisterAnimalVeterinaryEventRequest" in vet
        cull = herriot._build_terminate_registration({"event_id": str(uuid.uuid4()), "animal_id": str(uuid.uuid4()), "animal_inv": "INV-1",
                                                      "event_date": "2026-01-01", "reason": "sale"})
        assert "TerminateAnimalRegistrationRequest" in cull
        weighing = herriot._build_register_weighing({"event_id": str(uuid.uuid4()), "animal_id": str(uuid.uuid4()), "animal_inv": "INV-1",
                                                     "event_date": "2026-01-01", "weight_kg": "40.5"})
        assert "weighing" in weighing

    @pytest.mark.parametrize("xml", ["", "<not-xml", "<animal><guid></guid></animal>"])
    def test_result_without_guid_is_ignored(self, xml):
        assert herriot._result_ids(PollResult(state="COMPLETED", is_terminal=True, result_data_xml=xml)) is None

    def test_result_handlers_save_refs(self):
        event = OutboxEventFactory(payload={"identifier_id": str(uuid.uuid4()), "value": "643"})
        result = PollResult(state="COMPLETED", is_terminal=True,
                            result_data_xml="<x><guid>G-1</guid><uuid>U-1</uuid></x>")
        herriot._on_identifier_registered(event, result)
        vet_event = OutboxEventFactory(entity_id=uuid.uuid4(), payload={})
        herriot._on_vet_event_registered(vet_event, PollResult(state="COMPLETED", is_terminal=True,
                                                               result_data_xml="<x><guid>G-2</guid></x>"))
        herriot._on_animal_registered(OutboxEventFactory(payload={}), result)  # нет id животного — пропуск
        refs = dict(VetisEntityRef.objects.values_list("local_entity_type", "external_number"))
        assert refs == {"identifier": "643", "vet_event": ""}


@pytest.mark.django_db
class TestProcessorBranches:
    def processor(self, **client_kw):
        return services.VetisOutboxProcessor(client=mock.Mock(**client_kw))

    def test_skips_and_dead_letters(self):
        proc = self.processor()
        assert proc.submit_event(OutboxEventFactory(status=S.SENT)) is None
        assert proc.poll_event(OutboxEventFactory(status=S.PENDING)) is None
        empty = OutboxEventFactory(status=S.AWAITING_RESULT, application_id="")
        assert proc.poll_event(empty) is None
        empty.refresh_from_db()
        assert empty.status == S.DEAD_LETTER

    def awaiting(self):
        return OutboxEventFactory(status=S.AWAITING_RESULT, application_id="APP-1",
                                  expires_at=timezone.now() + timedelta(days=1))

    def test_poll_errors(self):
        event = self.awaiting()
        self.processor(poll=mock.Mock(side_effect=VetisTTLExpired("gone"))).poll_event(event)
        assert event.status == S.EXPIRED
        event = self.awaiting()
        self.processor(poll=mock.Mock(side_effect=VetisFault("soap"))).poll_event(event)
        assert event.status == S.AWAITING_RESULT and event.error.startswith("VetisFault")

    def test_unknown_terminal_state(self):
        event = self.awaiting()
        result = PollResult(state="WITHDRAWN", is_terminal=True)
        self.processor(poll=mock.Mock(return_value=result)).poll_event(event)
        assert event.status == S.DEAD_LETTER

    def test_submit_fault_is_retried(self):
        event = OutboxEventFactory(status=S.PENDING, event_type="animal.created",
                                   payload={"animal_id": str(uuid.uuid4())})
        proc = self.processor(submit=mock.Mock(side_effect=VetisFault("soap")))
        with mock.patch.object(herriot, "_build_register_animal", return_value="<x/>"), \
                mock.patch.dict(op_base._REGISTRY, {"animal.created": op_base.OperationSpec(
                    "animal.created", "AMS.HRT.1.RegisterAnimal", builder=lambda p: "<x/>")}):
            proc.submit_event(event)
        assert event.status == S.FAILED and event.next_retry_at

    def test_facades_survive_unexpected_errors(self, settings):
        settings.HERRIOT_ENABLED = True
        event = OutboxEventFactory(status=S.PENDING)
        with mock.patch.object(services, "VetisOutboxProcessor", side_effect=RuntimeError("boom")):
            services.process_outbox_event(event)
            assert event.error.startswith("unexpected")
            services.poll_outbox_event(event)
            assert event.error.startswith("unexpected poll")
        settings.HERRIOT_ENABLED = False
        assert services.poll_outbox_event(event) is None

    def test_retry_rules(self):
        with pytest.raises(services.OutboxRetryError):
            services.retry_outbox_event(OutboxEventFactory(status=S.SENT))
        manual = OutboxEventFactory(status=S.MANUAL, event_type="animal.created",
                                    result_payload={"on_complete_failed": True, "data_xml": "<x/>"})
        with mock.patch.object(services.VetisOutboxProcessor, "_apply_on_complete", return_value=False):
            assert "не удалось" in services.retry_outbox_event(manual)


@pytest.mark.django_db
class TestReconciliationErrors:
    def test_fetch_failure_is_recorded(self):
        tenant = TenantFactory()
        client = mock.Mock(get_changes=mock.Mock(side_effect=RuntimeError("503")))
        with pytest.raises(RuntimeError):
            reconciliation.pull_changes(tenant, "animal", client=client)
        assert ReconciliationCheckpoint.objects.get(tenant=tenant).last_error == "503"

    def test_all_tenants_continue_after_failure(self):
        VetisEntityRef.objects.create(tenant=TenantFactory(), local_entity_type="animal", local_entity_id=uuid.uuid4(),
                                      entity_guid="G")
        with mock.patch.object(reconciliation, "pull_changes", side_effect=RuntimeError("x")):
            assert reconciliation.pull_changes_for_all_tenants("animal") == []


@pytest.mark.django_db
class TestSignals:
    def test_correction_without_original_outbox(self):
        original = WeighingRecordFactory()
        OutboxEvent.objects.all().delete()
        correction = WeighingRecordFactory(tenant=original.tenant, animal=original.animal, correction_of=original,
                                           recorded_by=original.recorded_by)
        assert OutboxEvent.objects.get().entity_id == correction.pk

    def test_correction_of_sent_event_with_mapper_error(self):
        original = WeighingRecordFactory()
        OutboxEvent.objects.filter(entity_id=original.pk).update(status=S.SENT, application_id="APP-9")
        with mock.patch.object(signals, "map_weighing_to_herriot", side_effect=ValueError("bad weight")):
            WeighingRecordFactory(tenant=original.tenant, animal=original.animal, correction_of=original,
                                  recorded_by=original.recorded_by)
        corrected = OutboxEvent.objects.get(event_type="weighing.corrected")
        assert "mapper_error" in str(corrected.payload)

    def test_animal_and_identifier_edge_cases(self):
        animal = AnimalFactory()
        signals.on_animal_created(sender=type(animal), instance=animal, created=False)  # нет снимка «до»
        from apps.core.models import AnimalIdentifier

        ident = AnimalIdentifier.objects.create(tenant=animal.tenant, animal=animal, identifier_type="rfid",
                                                value="643000000000001", applied_at=date(2026, 1, 1))
        ident.is_active = False
        ident.save()
        assert not OutboxEvent.objects.filter(event_type="identifier.removed").exists()


@pytest.mark.django_db
class TestModelsApiPages:
    def test_str(self):
        tenant = TenantFactory()
        objects = [
            (OutboxEvent(event_type="a.b", status=S.PENDING, created_at=NOW), "03.02.2026"),
            (SyncLog(direction="out", system="herriot", event_type="a.b", status="ok"), "herriot.a.b"),
            (SyncConflictLog(entity_type="animal", entity_id=uuid.uuid4(), field="name"), "[pending]"),
            (SyncConflictLog(entity_type="animal", entity_id=uuid.uuid4(), field="name", resolved_at=NOW),
             "[resolved]"),
            (VetisEntityRef(service="herriot", local_entity_type="animal", local_entity_id=uuid.uuid4(),
                            entity_guid="G"), "→ G"),
            (VetisDictionaryEntry(dict_name="unit", name="кг", guid="G2"), "[unit] кг"),
            (ReconciliationCheckpoint(tenant=tenant, entity_type="animal"), ":animal@"),
            (ReconciliationConflict(entity_type="animal", entity_guid="G3", status="open"), "animal#G3"),
        ]
        for obj, part in objects:
            assert part in str(obj)

    def test_api_filters_and_no_tenant(self):
        tenant = TenantFactory()
        api = APIClient()
        api.force_authenticate(UserFactory(tenant=tenant, role="admin"))
        OutboxEventFactory(tenant=tenant, status=S.SENT)
        SyncConflictLog.objects.create(tenant=tenant, entity_type="animal", entity_id=uuid.uuid4(), field="name",
                                       local_value=1, remote_value=2)
        assert api.get("/api/outbox/", {"status": "sent"}).json()["count"] == 1
        assert api.get("/api/sync-conflicts/", {"pending": "true"}).json()["count"] == 1
        api.get("/api/sync-logs/")
        lonely = APIClient()
        lonely.force_authenticate(UserFactory(tenant=None, role="admin"))
        for path in ("outbox", "sync-logs", "sync-conflicts"):
            assert lonely.get(f"/api/{path}/").json()["count"] == 0

    def test_pages(self):
        tenant = TenantFactory()
        client = Client()
        client.force_login(UserFactory(tenant=tenant, role="admin"))
        assert client.get("/sync/conflicts/", {"status": "resolved"}).status_code == 200
        sent = OutboxEventFactory(tenant=tenant, status=S.SENT)
        assert client.post(f"/sync/outbox/{sent.pk}/retry/").status_code == 302
        manual = OutboxEventFactory(tenant=tenant, status=S.MANUAL)
        assert client.post(f"/sync/outbox/{manual.pk}/resolve/", {"note": "x" * 600}).status_code == 302
        manual.refresh_from_db()
        assert manual.status == S.MANUAL
        nobody = Client()
        nobody.force_login(UserFactory(tenant=None, role="admin"))
        assert nobody.get("/sync/conflicts/").status_code == 200



@pytest.mark.django_db
def test_poll_facade_and_unfiltered_changes(settings):
    from apps.integration.transport.mock_client import MockVetisClient

    settings.HERRIOT_ENABLED = True
    with mock.patch.object(services, "VetisOutboxProcessor") as processor:
        services.poll_outbox_event(OutboxEventFactory(status=S.AWAITING_RESULT))
    processor.return_value.poll_event.assert_called_once()
    MockVetisClient.reset()
    assert MockVetisClient().get_changes(entity_type="animal", since=None, until=None) == []
