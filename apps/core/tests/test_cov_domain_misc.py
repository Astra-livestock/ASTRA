"""
Учёт событий, ветеринария, рационы и видовые модули — оставшиеся ветки:
коррекция перемещения через API, отмена ветдействия, проверки
сериализаторов, выдача рациона с нулевой строкой, API без хозяйства и
подписи моделей.
"""
from datetime import date
from decimal import Decimal

import pytest
from django.apps import apps as django_apps
from django.core.exceptions import ValidationError
from rest_framework.test import APIClient

from apps.accounts.tests.factories import UserFactory
from apps.core.tests.factories import AnimalFactory, HousingGroupFactory
from apps.events.tests.factories import CullingDecisionFactory, TransferRecordFactory, WeighingRecordFactory
from apps.feed.models import FeedItem, FeedWarehouse
from apps.rations.models import Ration, RationAssignment, RationLine
from apps.rations.services import FeedingRequest, feed_group
from apps.veterinary.models import VetDrug, VeterinaryAction, VetSchedule
from apps.veterinary.services import complete_matching_schedule

pytestmark = pytest.mark.django_db
TODAY = date.today()


def api_for(role, tenant):
    api = APIClient()
    api.force_authenticate(UserFactory(role=role, tenant=tenant))
    return api


class TestEventsApi:
    def test_transfer_correction_and_same_group(self):
        animal = AnimalFactory()
        first, second = (HousingGroupFactory(tenant=animal.tenant, species=animal.species) for _ in range(2))
        api = api_for("admin", animal.tenant)
        created = api.post("/api/transfers/", {"animal": str(animal.pk), "to_group": str(first.pk),
                                                "event_date": TODAY.isoformat()}, format="json")
        assert created.status_code == 201
        corrected = api.post(f"/api/transfers/{created.json()['id']}/correct/", {"to_group": str(second.pk)},
                             format="json")
        assert corrected.status_code == 201
        animal.refresh_from_db()
        assert animal.current_group == second
        same = api.post("/api/transfers/", {"animal": str(animal.pk), "to_group": str(second.pk),
                                             "event_date": TODAY.isoformat()}, format="json")
        assert same.status_code == 400 and "to_group" in same.json()

    def test_without_tenant(self):
        api = api_for("admin", None)
        for path in ("weighings", "vet-actions", "vet-drugs", "vet-schedules"):
            assert api.get(f"/api/{path}/").json()["count"] == 0, path


class TestVeterinary:
    def test_cancel_action_and_schedule_filter(self):
        animal = AnimalFactory()
        api = api_for("admin", animal.tenant)
        action = VeterinaryAction.objects.create(tenant=animal.tenant, animal=animal, action_type="vaccination",
                                                 event_date=TODAY)
        cancel = api.post(f"/api/vet-actions/{action.pk}/cancel/", {}, format="json")
        assert cancel.status_code == 201 and cancel.json()["action_type"] == "vaccination"
        assert complete_matching_schedule(VeterinaryAction.objects.get(pk=cancel.json()["id"])) is None
        VetSchedule.objects.create(tenant=animal.tenant, animal=animal, action_type="vaccination",
                                   scheduled_date=TODAY)
        assert api.get("/api/vet-schedules/", {"status": "planned"}).json()["count"] == 1
        resp = api.post("/api/vet-schedules/", {"action_type": "vaccination", "scheduled_date": TODAY.isoformat()},
                        format="json")
        assert resp.status_code == 400

    def test_drug_rename_keeps_own_name(self):
        drug = VetDrug.objects.create(tenant=AnimalFactory().tenant, name="Ивермек")
        api = api_for("admin", drug.tenant)
        resp = api.patch(f"/api/vet-drugs/{drug.pk}/", {"name": "Ивермек"}, format="json")
        assert resp.status_code == 200 and str(drug) == "Ивермек"


class TestRations:
    @pytest.fixture
    def assignment(self):
        animal = AnimalFactory()
        group = HousingGroupFactory(tenant=animal.tenant, species=animal.species)
        type(animal).objects.filter(pk=animal.pk).update(current_group=group)
        tenant = animal.tenant
        ration = Ration.objects.create(name="Пустой", tenant=tenant)
        item = FeedItem.objects.create(sku="S", name="Соль", feed_type=FeedItem.FeedType.GRAIN,
                                       unit=FeedItem.Unit.KG, tenant=tenant)
        line = RationLine.objects.create(ration=ration, feed_item=item, quantity_per_head_per_day=Decimal("0"),
                                         tenant=tenant)
        assignment = RationAssignment.objects.create(ration=ration, housing_group=group, start_date=TODAY,
                                                     tenant=tenant)
        return assignment, line

    def test_zero_line_and_validation(self, assignment):
        assignment, line = assignment
        warehouse = FeedWarehouse.objects.create(name="Склад", tenant=assignment.tenant)
        feeding = feed_group(FeedingRequest(assignment=assignment, warehouse=warehouse, fed_at=TODAY))
        assert feeding.actual_cost == 0 and feeding.head_count == 1
        for kwargs in ({"days": 0}, {"head_count": 0}):
            with pytest.raises(ValidationError):
                feed_group(FeedingRequest(assignment=assignment, warehouse=warehouse, fed_at=TODAY, **kwargs))
        assert all(str(obj) for obj in (assignment.ration, line, assignment, feeding))

    def test_api_create(self, assignment):
        assignment, _ = assignment
        api = api_for("admin", assignment.tenant)
        resp = api.post("/api/rations/", {"name": "Новый"}, format="json")
        assert resp.status_code == 201
        resp = api.post("/api/ration-assignments/", {"ration": resp.json()["id"],
                                                     "housing_group": str(assignment.housing_group_id),
                                                     "start_date": TODAY.isoformat()}, format="json")
        assert resp.status_code == 201


def test_event_labels():
    animal = AnimalFactory()
    group = HousingGroupFactory(tenant=animal.tenant, species=animal.species)
    events = [WeighingRecordFactory(animal=animal), TransferRecordFactory(animal=animal, to_group=group),
              CullingDecisionFactory(animal=animal)]
    assert all(str(animal) in str(e) for e in events)


@pytest.mark.parametrize("label", ["species_mrs", "species_cattle_dairy", "species_cattle_beef", "species_equine"])
def test_species_model_labels(label):
    animal = AnimalFactory()
    for model in django_apps.get_app_config(label).get_models():
        obj = model(animal=animal)
        assert str(animal) in str(obj), model.__name__
