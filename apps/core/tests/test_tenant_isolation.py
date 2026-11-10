"""
Изоляция хозяйств на путях ЗАПИСИ REST API (.full-review: A-C1, Q-C1, S-H6, T-C1)
и правила записи животного (Q-H3, A-H3, Q-H2).

Сценарий атаки: сотрудник хозяйства A знает UUID объекта хозяйства B и
подставляет его в запрос. Ожидание: 400/404, чужой объект не меняется.
"""
from datetime import date

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.models import Animal
from apps.core.tests.factories import AnimalFactory, HousingGroupFactory, LocationFactory
from apps.events.models import CullingDecision, WeighingRecord
from apps.veterinary.models import VeterinaryAction, VetSchedule


@pytest.fixture
def own():
    user = UserFactory(role="admin")
    client = APIClient()
    client.force_authenticate(user=user)
    return user, client


@pytest.fixture
def foreign_tenant():
    return TenantFactory()


def _weighing(animal, user, weight=40):
    return WeighingRecord.objects.create(
        animal=animal, event_date=date.today(), weight=weight,
        tenant=animal.tenant, recorded_by=user,
    )


@pytest.mark.django_db
class TestForeignReferencesRejected:
    def test_patch_animal_mother_from_other_tenant(self, own, foreign_tenant):
        user, client = own
        mine = AnimalFactory(tenant=user.tenant, sex="female")
        theirs = AnimalFactory(tenant=foreign_tenant, sex="female")
        resp = client.patch(f"/api/animals/{mine.id}/", {"mother": str(theirs.id)}, format="json")
        assert resp.status_code == 400
        mine.refresh_from_db()
        assert mine.mother_id is None

    def test_put_location_parent_from_other_tenant(self, own, foreign_tenant):
        user, client = own
        mine = LocationFactory(tenant=user.tenant)
        theirs = LocationFactory(tenant=foreign_tenant)
        resp = client.patch(f"/api/locations/{mine.id}/", {"parent": str(theirs.id)}, format="json")
        assert resp.status_code == 400
        mine.refresh_from_db()
        assert mine.parent_id is None

    def test_vet_schedule_completed_action_from_other_tenant(self, own, foreign_tenant):
        user, client = own
        animal = AnimalFactory(tenant=user.tenant)
        foreign_animal = AnimalFactory(tenant=foreign_tenant)
        foreign_action = VeterinaryAction.objects.create(
            animal=foreign_animal, event_date=date.today(), action_type="inspection",
            tenant=foreign_tenant, recorded_by=UserFactory(tenant=foreign_tenant),
        )
        schedule = VetSchedule.objects.create(
            animal=animal, action_type="inspection", scheduled_date=date.today(),
            tenant=user.tenant, created_by=user,
        )
        resp = client.patch(
            f"/api/vet-schedules/{schedule.id}/", {"completed_action": str(foreign_action.id)}, format="json",
        )
        assert resp.status_code == 400

    def test_correct_foreign_event_is_404_and_untouched(self, own, foreign_tenant):
        user, client = own
        foreign_event = _weighing(AnimalFactory(tenant=foreign_tenant), UserFactory(tenant=foreign_tenant))
        resp = client.post(f"/api/weighings/{foreign_event.id}/correct/", {"weight": "1"}, format="json")
        assert resp.status_code == 404
        resp = client.post(f"/api/weighings/{foreign_event.id}/cancel/", {}, format="json")
        assert resp.status_code == 404
        foreign_event.refresh_from_db()
        assert foreign_event.is_effective is True

    def test_plain_post_with_foreign_correction_of_does_not_touch_it(self, own, foreign_tenant):
        user, client = own
        animal = AnimalFactory(tenant=user.tenant)
        foreign_event = _weighing(AnimalFactory(tenant=foreign_tenant), UserFactory(tenant=foreign_tenant))
        resp = client.post("/api/weighings/", {
            "animal": str(animal.id), "event_date": str(date.today()), "weight": "40",
            "correction_of": str(foreign_event.id), "cancels": str(foreign_event.id),
        }, format="json")
        assert resp.status_code == 201
        foreign_event.refresh_from_db()
        assert foreign_event.is_effective is True
        assert foreign_event.superseded_by_id is None

    def test_user_without_tenant_gets_no_related_choices(self):
        from apps.core.serializers import AnimalCreateSerializer

        user = UserFactory(role="support", tenant=None)
        request = type("R", (), {"user": user})()
        serializer = AnimalCreateSerializer(context={"request": request})
        assert serializer.fields["current_group"].queryset.count() == 0


@pytest.mark.django_db
class TestAnimalWriteRules:
    def test_duplicate_inventory_number_via_api_is_400(self, own):
        user, client = own
        existing = AnimalFactory(tenant=user.tenant)
        resp = client.post("/api/animals/", {
            "inventory_number": existing.inventory_number,
            "species": str(existing.species_id), "breed": str(existing.breed_id),
            "sex": "female", "date_of_birth": "2024-01-01",
        }, format="json")
        assert resp.status_code == 400
        assert "inventory_number" in resp.json()

    def test_duplicate_rfid_via_patch_is_400(self, own):
        user, client = own
        AnimalFactory(tenant=user.tenant, rfid_tag="RFID-1")
        other = AnimalFactory(tenant=user.tenant)
        resp = client.patch(f"/api/animals/{other.id}/", {"rfid_tag": "RFID-1"}, format="json")
        assert resp.status_code == 400

    def test_duplicate_identifier_is_400(self, own):
        user, client = own
        animal = AnimalFactory(tenant=user.tenant)
        payload = {"animal": str(animal.id), "identifier_type": "ear_tag", "value": "TAG-1",
                   "applied_at": str(date.today())}
        assert client.post("/api/identifiers/", payload, format="json").status_code == 201
        assert client.post("/api/identifiers/", payload, format="json").status_code == 400

    def test_status_culled_only_via_culling_event(self, own):
        user, client = own
        animal = AnimalFactory(tenant=user.tenant)
        resp = client.patch(f"/api/animals/{animal.id}/", {"status": "culled"}, format="json")
        assert resp.status_code == 400
        resp = client.patch(f"/api/animals/{animal.id}/", {"status": "quarantine"}, format="json")
        assert resp.status_code == 200

    def test_current_group_changes_only_via_transfer(self, own):
        user, client = own
        animal = AnimalFactory(tenant=user.tenant)
        group = HousingGroupFactory(tenant=user.tenant)
        client.patch(f"/api/animals/{animal.id}/", {"current_group": str(group.id)}, format="json")
        animal.refresh_from_db()
        assert animal.current_group_id != group.id

    def test_invalid_uuid_filter_is_400_not_500(self, own):
        _, client = own
        resp = client.get("/api/weighings/?animal=not-a-uuid")
        assert resp.status_code == 400


@pytest.mark.django_db
class TestCancelViaApi:
    def test_cancel_weighing_needs_only_reason(self, own):
        user, client = own
        animal = AnimalFactory(tenant=user.tenant)
        original = _weighing(animal, user, weight=40)
        resp = client.post(f"/api/weighings/{original.id}/cancel/", {"reason_code": "error"}, format="json")
        assert resp.status_code == 201, resp.content
        original.refresh_from_db()
        assert original.is_effective is False
        animal.refresh_from_db()
        assert animal.last_weight is None

    def test_cancel_event_not_listed_as_effective(self, own):
        user, client = own
        animal = AnimalFactory(tenant=user.tenant)
        original = _weighing(animal, user)
        client.post(f"/api/weighings/{original.id}/cancel/", {"reason_code": "error"}, format="json")
        assert client.get("/api/weighings/").json()["count"] == 0

    def test_cancel_culling_restores_status(self, own):
        user, client = own
        animal = AnimalFactory(tenant=user.tenant)
        resp = client.post("/api/cullings/", {
            "animal": str(animal.id), "event_date": str(date.today()), "reason": "health",
        }, format="json")
        assert resp.status_code == 201, resp.content
        animal.refresh_from_db()
        assert animal.status == Animal.Status.CULLED
        culling = CullingDecision.objects.get(pk=resp.json()["id"])
        resp = client.post(f"/api/cullings/{culling.id}/cancel/", {"reason_code": "error"}, format="json")
        assert resp.status_code == 201, resp.content
        animal.refresh_from_db()
        assert animal.status == Animal.Status.ACTIVE

    def test_correction_and_cancel_are_audited(self, own):
        from apps.accounts.models import UserActionLog

        user, client = own
        original = _weighing(AnimalFactory(tenant=user.tenant), user)
        client.post(f"/api/weighings/{original.id}/correct/", {"weight": "41"}, format="json")
        assert UserActionLog.objects.filter(user=user, action="event_corrected").exists()


@pytest.mark.django_db
def test_vet_action_detail_shows_full_chain_of_own_tenant_only():
    from django.test import Client

    vet = UserFactory(role="vet")
    animal = AnimalFactory(tenant=vet.tenant)
    api = APIClient()
    api.force_authenticate(user=vet)
    first = VeterinaryAction.objects.create(
        animal=animal, event_date=date.today(), action_type="inspection",
        tenant=vet.tenant, recorded_by=vet, diagnosis="v1",
    )
    second_id = api.post(f"/api/vet-actions/{first.id}/correct/", {"diagnosis": "v2"}, format="json").json()["id"]
    third_id = api.post(f"/api/vet-actions/{second_id}/correct/", {"diagnosis": "v3"}, format="json").json()["id"]

    web = Client()
    web.force_login(vet)
    resp = web.get(f"/vet/{first.id}/")
    chain = [a.pk for a in resp.context["correction_chain"]]
    assert [str(pk) for pk in chain] == [str(first.id), second_id, third_id]


@pytest.mark.django_db
def test_cancelled_weighing_excluded_from_analytics(own):
    """Событие-отмена недействующее: ни оно, ни отменённое не считаются (Q-H1)."""
    user, client = own
    animal = AnimalFactory(tenant=user.tenant)
    keep = _weighing(animal, user, weight=50)
    wrong = _weighing(animal, user, weight=500)
    client.post(f"/api/weighings/{wrong.id}/cancel/", {"reason_code": "error"}, format="json")

    summary = client.get("/api/analytics/events/?months=1").json()["summary"]
    assert summary["weighings"] == 1
    animal.refresh_from_db()
    assert float(animal.last_weight) == float(keep.weight)


@pytest.mark.django_db
def test_web_and_api_events_follow_same_rules(own):
    """Web-форма пишет аудит; API берёт from_group из текущей группы (A-H4)."""
    from django.test import Client

    from apps.accounts.models import UserActionLog
    from apps.events.models import TransferRecord

    user, api = own
    group_a = HousingGroupFactory(tenant=user.tenant)
    group_b = HousingGroupFactory(tenant=user.tenant)
    animal = AnimalFactory(tenant=user.tenant, current_group=group_a)

    web = Client()
    web.force_login(user)
    web.post("/weighings/create/", {"animal": str(animal.id), "event_date": str(date.today()), "weight": "51"})
    assert UserActionLog.objects.filter(user=user, action="weighingrecord_created").exists()

    resp = api.post("/api/transfers/", {
        "animal": str(animal.id), "event_date": str(date.today()), "to_group": str(group_b.id),
    }, format="json")
    assert resp.status_code == 201, resp.content
    assert TransferRecord.objects.get(pk=resp.json()["id"]).from_group == group_a
    animal.refresh_from_db()
    assert animal.current_group == group_b


@pytest.mark.django_db
def test_shared_breeds_cannot_be_renamed_by_tenant_admin(own):
    """Порода общая для хозяйств: переименование только суперпользователем (S-M2)."""
    from apps.core.models import Breed

    _, client = own
    breed = AnimalFactory().breed
    resp = client.patch(f"/api/breeds/{breed.id}/", {"name": "<img src=x onerror=alert(1)>"}, format="json")
    assert resp.status_code == 403
    assert Breed.objects.get(pk=breed.pk).name == breed.name
    dup = client.post("/api/breeds/", {"name": breed.name.upper(), "species": str(breed.species_id)}, format="json")
    assert dup.status_code == 400


@pytest.mark.django_db
def test_chain_rules_history_and_group_timeline(own):
    """A-11: коррекция не меняет животное; A-15: история; отмена перемещения в timeline."""
    from apps.core.models import AnimalGroupHistory
    from apps.events.models import TransferRecord

    user, client = own
    animal = AnimalFactory(tenant=user.tenant)
    other = AnimalFactory(tenant=user.tenant)
    w = _weighing(animal, user)
    resp = client.post(f"/api/weighings/{w.id}/correct/", {"animal": str(other.id), "weight": "1"}, format="json")
    assert resp.status_code == 400

    client.post(f"/api/weighings/{w.id}/correct/", {"weight": "41"}, format="json")
    w.refresh_from_db()
    assert w.history.filter(is_effective=False).exists(), "смена флага должна попасть в историю"

    g1, g2 = HousingGroupFactory(tenant=user.tenant), HousingGroupFactory(tenant=user.tenant)
    animal.current_group = g1
    animal.save()
    t = client.post("/api/transfers/", {"animal": str(animal.id), "event_date": str(date.today()),
                                         "to_group": str(g2.id)}, format="json").json()
    client.post(f"/api/transfers/{t['id']}/cancel/", {"reason_code": "error"}, format="json")
    animal.refresh_from_db()
    assert animal.current_group == g1
    assert AnimalGroupHistory.objects.filter(animal=animal, from_group=g2, to_group=g1).exists()
    assert TransferRecord.objects.filter(pk=t["id"], is_effective=False).exists()


@pytest.mark.django_db
def test_cancel_culling_restores_previous_status(own):
    """M-2: больной → выбракован → отмена → снова «болен», а не «активен»."""
    user, client = own
    animal = AnimalFactory(tenant=user.tenant, status=Animal.Status.SICK)
    resp = client.post("/api/cullings/", {"animal": str(animal.id), "event_date": str(date.today()),
                                          "reason": "health"}, format="json")
    client.post(f"/api/cullings/{resp.json()['id']}/cancel/", {"reason_code": "error"}, format="json")
    animal.refresh_from_db()
    assert animal.status == Animal.Status.SICK


@pytest.mark.django_db
def test_only_one_primary_identifier_via_api(own):
    """M-7: правило «один основной» работает и в API."""
    from apps.core.models import AnimalIdentifier

    user, client = own
    animal = AnimalFactory(tenant=user.tenant)
    for value in ("P-1", "P-2"):
        resp = client.post("/api/identifiers/", {"animal": str(animal.id), "identifier_type": "ear_tag",
                                                 "value": value, "applied_at": str(date.today()),
                                                 "is_primary": True}, format="json")
        assert resp.status_code == 201
    primaries = AnimalIdentifier.objects.filter(animal=animal, is_primary=True)
    assert [i.value for i in primaries] == ["P-2"]


@pytest.mark.django_db
def test_admin_cannot_deactivate_self_via_api(own):
    """M-14: как и в web."""
    user, client = own
    assert client.delete(f"/api/users/{user.id}/").status_code == 400
    user.refresh_from_db()
    assert user.is_active


@pytest.mark.django_db
def test_api_user_create_uses_password_validators(own):
    _, client = own
    resp = client.post("/api/users/", {"email": "x@farm.ru", "password": "1234567890", "role": "viewer"},
                       format="json")
    assert resp.status_code == 400 and "password" in resp.json()


@pytest.mark.django_db
def test_reconciliation_ignores_other_tenants_refs():
    """M-12: изменения для хозяйства A не трогают ссылку хозяйства B."""
    from django.utils import timezone

    from apps.accounts.tests.factories import TenantFactory
    from apps.integration.models import VetisEntityRef
    from apps.integration.reconciliation import pull_changes
    from apps.integration.transport.base import ChangeRecord
    from apps.integration.transport.mock_client import MockVetisClient

    MockVetisClient.reset()
    a, b = TenantFactory(), TenantFactory()
    animal_b = AnimalFactory(tenant=b)
    VetisEntityRef.objects.create(local_entity_type="animal", local_entity_id=animal_b.pk,
                                  entity_guid="shared-guid", record_uuid="old", tenant=b)
    MockVetisClient.inject_change("animal", ChangeRecord(
        entity_guid="shared-guid", record_uuid="new", change_type="UPDATED",
        modified_at=timezone.now().isoformat(), payload={},
    ))
    summary = pull_changes(a, "animal", client=MockVetisClient())
    MockVetisClient.reset()
    assert summary.unknown == 1
    assert VetisEntityRef.objects.get(entity_guid="shared-guid").record_uuid == "old"


@pytest.mark.django_db
def test_pwa_and_api_lookup_agree_on_legacy_rfid(own):
    """M-6: RFID только в Animal.rfid_tag находят и PWA, и API."""
    from django.test import Client

    user, api = own
    animal = AnimalFactory(tenant=user.tenant, rfid_tag="LEGACY-RFID-1")
    web = Client()
    web.force_login(user)
    assert web.get("/m/lookup/?value=LEGACY-RFID-1").json()["animal"]["id"] == str(animal.id)
    resp = api.get("/api/animals/by-identifier/?value=LEGACY-RFID-1")
    assert resp.status_code == 200 and resp.json()["animal"]["id"] == str(animal.id)


@pytest.mark.django_db
def test_orm_save_rejects_cross_tenant_links():
    """A-12: изоляция на уровне модели — для любого кода, не только форм/API."""
    from django.core.exceptions import ValidationError

    from apps.accounts.tests.factories import TenantFactory

    mine, theirs = TenantFactory(), TenantFactory()
    animal = AnimalFactory(tenant=mine)
    foreign_group = HousingGroupFactory(tenant=theirs)
    animal.current_group = foreign_group
    with pytest.raises(ValidationError):
        animal.save()
    with pytest.raises(ValidationError):
        from apps.events.models import WeighingRecord

        WeighingRecord.objects.create(animal=AnimalFactory(tenant=theirs), event_date=date.today(),
                                      weight=1, tenant=mine)


@pytest.mark.django_db
def test_animal_autocomplete_is_tenant_scoped():
    """P-M11: подсказки вместо <select> со всем стадом — только своё хозяйство."""
    from django.test import Client

    from apps.accounts.tests.factories import TenantFactory

    user = UserFactory(role="zootech")
    AnimalFactory(tenant=user.tenant, inventory_number="FIND-001")
    AnimalFactory(tenant=TenantFactory(), inventory_number="FIND-999")
    web = Client()
    web.force_login(user)
    labels = [r["label"] for r in web.get("/animals/autocomplete/?q=find").json()["results"]]
    assert len(labels) == 1 and labels[0].startswith("FIND-001")
    page = web.get("/weighings/create/").content.decode()
    assert "animal-picker-input" in page and "FIND-001" not in page  # стадо не выгружается в форму
