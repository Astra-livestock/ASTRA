from datetime import date

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.tests.factories import (
    AnimalFactory,
    BreedFactory,
    HousingGroupFactory,
    LocationFactory,
    SpeciesFactory,
)
from apps.events.models import WeighingRecord


@pytest.mark.django_db
class TestAnalyticsAPI:
    def setup_method(self):
        self.client = APIClient()
        self.tenant = TenantFactory()
        self.admin = UserFactory(role="admin", tenant=self.tenant)
        self.species = SpeciesFactory()
        self.breed = BreedFactory(species=self.species)
        self.client.force_authenticate(user=self.admin)

    def test_herd_composition(self):
        AnimalFactory(tenant=self.tenant, species=self.species, breed=self.breed)
        AnimalFactory(tenant=self.tenant, species=self.species, breed=self.breed)
        resp = self.client.get("/api/analytics/herd/")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 2
        assert len(data["by_species"]) >= 1

    def test_weight_analytics(self):
        animal = AnimalFactory(tenant=self.tenant, species=self.species, breed=self.breed)
        WeighingRecord.objects.create(
            animal=animal, event_date=date.today(),
            weight=45, tenant=self.tenant, recorded_by=self.admin,
        )
        resp = self.client.get("/api/analytics/weights/")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["monthly"]) >= 1

    def test_events_analytics(self):
        resp = self.client.get("/api/analytics/events/")
        assert resp.status_code == 200
        data = resp.json()
        assert "summary" in data
        assert "weighings" in data["summary"]

    def test_group_occupancy(self):
        loc = LocationFactory(tenant=self.tenant)
        group = HousingGroupFactory(
            tenant=self.tenant, species=self.species,
            location=loc, capacity=20,
        )
        AnimalFactory(
            tenant=self.tenant, species=self.species,
            breed=self.breed, current_group=group,
        )
        resp = self.client.get("/api/analytics/groups/")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["groups"]) >= 1
        assert data["groups"][0]["animal_count"] == 1

    def test_viewer_can_access_analytics(self):
        viewer = UserFactory(role="viewer", tenant=self.tenant)
        self.client.force_authenticate(user=viewer)
        resp = self.client.get("/api/analytics/herd/")
        assert resp.status_code == 200

    def test_support_cannot_access_analytics(self):
        support = UserFactory(role="support", tenant=self.tenant)
        self.client.force_authenticate(user=support)
        resp = self.client.get("/api/analytics/herd/")
        assert resp.status_code == 403
