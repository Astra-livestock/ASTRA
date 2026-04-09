from datetime import date

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.tests.factories import AnimalFactory, BreedFactory, SpeciesFactory
from apps.veterinary.models import VetDrug, VeterinaryAction, VetSchedule

from .factories import VetDrugFactory


@pytest.mark.django_db
class TestVeterinaryActionAPI:
    def setup_method(self):
        self.client = APIClient()
        self.tenant = TenantFactory()
        self.vet = UserFactory(role="vet", tenant=self.tenant)
        self.species = SpeciesFactory()
        self.breed = BreedFactory(species=self.species)
        self.animal = AnimalFactory(tenant=self.tenant, species=self.species, breed=self.breed)
        self.drug = VetDrugFactory(tenant=self.tenant)
        self.client.force_authenticate(user=self.vet)

    def test_create_vet_action(self):
        resp = self.client.post("/api/vet-actions/", {
            "animal": str(self.animal.id),
            "event_date": "2025-06-01",
            "action_type": "vaccination",
            "drug": str(self.drug.id),
            "dose": "2 мл в/м",
        })
        assert resp.status_code == 201
        assert resp.json()["action_type"] == "vaccination"

    def test_list_vet_actions(self):
        VeterinaryAction.objects.create(
            animal=self.animal, event_date=date.today(),
            action_type="inspection", tenant=self.tenant,
            recorded_by=self.vet,
        )
        resp = self.client.get("/api/vet-actions/")
        assert resp.status_code == 200
        assert resp.json()["count"] == 1

    def test_correction_marks_original_non_effective(self):
        original = VeterinaryAction.objects.create(
            animal=self.animal, event_date=date.today(),
            action_type="vaccination", drug=self.drug, dose="1 мл",
            tenant=self.tenant, recorded_by=self.vet,
        )
        resp = self.client.post("/api/vet-actions/", {
            "animal": str(self.animal.id),
            "event_date": str(date.today()),
            "action_type": "vaccination",
            "drug": str(self.drug.id),
            "dose": "2 мл",
            "correction_of": str(original.id),
            "reason_code": "wrong_dose",
            "correction_note": "Неверная дозировка",
        })
        assert resp.status_code == 201
        original.refresh_from_db()
        assert original.is_effective is False

    def test_zootech_cannot_create_vet_action(self):
        """RBAC: zootech не может создавать вет. действия (TABLE 14)."""
        zootech = UserFactory(role="zootech", tenant=self.tenant)
        self.client.force_authenticate(user=zootech)
        resp = self.client.post("/api/vet-actions/", {
            "animal": str(self.animal.id),
            "event_date": "2025-06-01",
            "action_type": "inspection",
        })
        assert resp.status_code == 403

    def test_filter_by_action_type(self):
        VeterinaryAction.objects.create(
            animal=self.animal, event_date=date.today(),
            action_type="vaccination", tenant=self.tenant, recorded_by=self.vet,
        )
        VeterinaryAction.objects.create(
            animal=self.animal, event_date=date.today(),
            action_type="inspection", tenant=self.tenant, recorded_by=self.vet,
        )
        resp = self.client.get("/api/vet-actions/?action_type=vaccination")
        assert resp.json()["count"] == 1


@pytest.mark.django_db
class TestVetDrugAPI:
    def setup_method(self):
        self.client = APIClient()
        self.tenant = TenantFactory()
        self.vet = UserFactory(role="vet", tenant=self.tenant)
        self.client.force_authenticate(user=self.vet)

    def test_create_drug(self):
        resp = self.client.post("/api/vet-drugs/", {
            "name": "Ивермек",
            "active_ingredient": "Ивермектин",
            "withdrawal_period_meat_days": 28,
            "withdrawal_period_milk_days": 7,
        })
        assert resp.status_code == 201

    def test_list_drugs(self):
        VetDrugFactory(tenant=self.tenant)
        resp = self.client.get("/api/vet-drugs/")
        assert resp.status_code == 200
        assert resp.json()["count"] == 1

    def test_drug_unique_per_tenant(self):
        VetDrugFactory(tenant=self.tenant, name="Ивермек")
        resp = self.client.post("/api/vet-drugs/", {"name": "Ивермек"})
        assert resp.status_code == 400


@pytest.mark.django_db
class TestVetScheduleAPI:
    def setup_method(self):
        self.client = APIClient()
        self.tenant = TenantFactory()
        self.vet = UserFactory(role="vet", tenant=self.tenant)
        self.species = SpeciesFactory()
        self.breed = BreedFactory(species=self.species)
        self.animal = AnimalFactory(tenant=self.tenant, species=self.species, breed=self.breed)
        self.client.force_authenticate(user=self.vet)

    def test_create_schedule(self):
        resp = self.client.post("/api/vet-schedules/", {
            "animal": str(self.animal.id),
            "action_type": "vaccination",
            "scheduled_date": "2025-07-01",
            "note": "Плановая вакцинация",
        })
        assert resp.status_code == 201
        assert resp.json()["status"] == "planned"

    def test_list_schedules(self):
        VetSchedule.objects.create(
            animal=self.animal, action_type="deworming",
            scheduled_date=date.today(), tenant=self.tenant,
            created_by=self.vet,
        )
        resp = self.client.get("/api/vet-schedules/")
        assert resp.status_code == 200
        assert resp.json()["count"] == 1
