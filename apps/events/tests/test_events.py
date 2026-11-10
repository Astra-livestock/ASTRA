from datetime import date

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.tests.factories import AnimalFactory, BreedFactory, HousingGroupFactory, LocationFactory, SpeciesFactory
from apps.events.models import WeighingRecord


@pytest.mark.django_db
class TestWeighingAPI:
    def setup_method(self):
        self.client = APIClient()
        self.tenant = TenantFactory()
        self.user = UserFactory(role="zootech", tenant=self.tenant)
        self.species = SpeciesFactory()
        self.breed = BreedFactory(species=self.species)
        self.animal = AnimalFactory(tenant=self.tenant, species=self.species, breed=self.breed)
        self.client.force_authenticate(user=self.user)

    def test_create_weighing(self):
        resp = self.client.post("/api/weighings/", {
            "animal": str(self.animal.id),
            "event_date": "2025-06-01",
            "weight": "45.50",
        })
        assert resp.status_code == 201
        # Check denormalized last_weight
        self.animal.refresh_from_db()
        assert float(self.animal.last_weight) == 45.50

    def test_list_weighings(self):
        WeighingRecord.objects.create(
            animal=self.animal, event_date=date.today(),
            weight=40, tenant=self.tenant, recorded_by=self.user,
        )
        resp = self.client.get("/api/weighings/")
        assert resp.status_code == 200
        assert resp.json()["count"] == 1

    def test_correction_marks_original_non_effective(self):
        original = WeighingRecord.objects.create(
            animal=self.animal, event_date=date.today(),
            weight=40, tenant=self.tenant, recorded_by=self.user,
        )
        resp = self.client.post(f"/api/weighings/{original.id}/correct/", {
            "weight": "42.00",
            "reason_code": "typo",
            "correction_note": "Ошибка при вводе",
        })
        assert resp.status_code == 201
        assert resp.json()["correction_of"] == str(original.id)
        original.refresh_from_db()
        assert original.is_effective is False

    def test_correction_of_in_plain_post_is_ignored(self):
        """correction_of только для чтения: обычный POST не может «погасить» событие."""
        original = WeighingRecord.objects.create(
            animal=self.animal, event_date=date.today(),
            weight=40, tenant=self.tenant, recorded_by=self.user,
        )
        resp = self.client.post("/api/weighings/", {
            "animal": str(self.animal.id),
            "event_date": str(date.today()),
            "weight": "42.00",
            "correction_of": str(original.id),
        })
        assert resp.status_code == 201
        assert resp.json()["correction_of"] is None
        original.refresh_from_db()
        assert original.is_effective is True

    def test_only_effective_by_default(self):
        WeighingRecord.objects.create(
            animal=self.animal, event_date=date.today(),
            weight=40, tenant=self.tenant, recorded_by=self.user,
            is_effective=False,
        )
        WeighingRecord.objects.create(
            animal=self.animal, event_date=date.today(),
            weight=42, tenant=self.tenant, recorded_by=self.user,
        )
        resp = self.client.get("/api/weighings/")
        assert resp.json()["count"] == 1

    def test_all_param_shows_non_effective(self):
        WeighingRecord.objects.create(
            animal=self.animal, event_date=date.today(),
            weight=40, tenant=self.tenant, recorded_by=self.user,
            is_effective=False,
        )
        resp = self.client.get("/api/weighings/?all=true")
        assert resp.json()["count"] == 1


@pytest.mark.django_db
class TestTransferAPI:
    def setup_method(self):
        self.client = APIClient()
        self.tenant = TenantFactory()
        self.user = UserFactory(role="zootech", tenant=self.tenant)
        self.species = SpeciesFactory()
        self.breed = BreedFactory(species=self.species)
        self.loc = LocationFactory(tenant=self.tenant)
        self.group1 = HousingGroupFactory(tenant=self.tenant, species=self.species, location=self.loc)
        self.group2 = HousingGroupFactory(tenant=self.tenant, species=self.species, location=self.loc)
        self.animal = AnimalFactory(
            tenant=self.tenant, species=self.species, breed=self.breed,
            current_group=self.group1,
        )
        self.client.force_authenticate(user=self.user)

    def test_create_transfer_updates_current_group(self):
        resp = self.client.post("/api/transfers/", {
            "animal": str(self.animal.id),
            "event_date": "2025-06-01",
            "to_group": str(self.group2.id),
        })
        assert resp.status_code == 201
        self.animal.refresh_from_db()
        assert self.animal.current_group_id == self.group2.id


@pytest.mark.django_db
class TestCullingAPI:
    def setup_method(self):
        self.client = APIClient()
        self.tenant = TenantFactory()
        self.user = UserFactory(role="zootech", tenant=self.tenant)
        self.species = SpeciesFactory()
        self.breed = BreedFactory(species=self.species)
        self.animal = AnimalFactory(tenant=self.tenant, species=self.species, breed=self.breed)
        self.client.force_authenticate(user=self.user)

    def test_culling_sets_animal_status(self):
        resp = self.client.post("/api/cullings/", {
            "animal": str(self.animal.id),
            "event_date": "2025-06-01",
            "reason": "age",
        })
        assert resp.status_code == 201
        self.animal.refresh_from_db()
        assert self.animal.status == "culled"
