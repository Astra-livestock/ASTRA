import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory

from .factories import AnimalFactory, BreedFactory, HousingGroupFactory, LocationFactory, SpeciesFactory


@pytest.mark.django_db
class TestAnimalAPI:
    def setup_method(self):
        self.client = APIClient()
        self.tenant = TenantFactory()
        self.admin = UserFactory(role="admin", tenant=self.tenant)
        self.species = SpeciesFactory(name="Овцы", code="sheep")
        self.breed = BreedFactory(name="Романовская", species=self.species)
        self.client.force_authenticate(user=self.admin)

    def test_list_animals(self):
        AnimalFactory(tenant=self.tenant, species=self.species, breed=self.breed)
        AnimalFactory(tenant=self.tenant, species=self.species, breed=self.breed)
        resp = self.client.get("/api/animals/")
        assert resp.status_code == 200
        assert resp.json()["count"] == 2

    def test_create_animal(self):
        resp = self.client.post("/api/animals/", {
            "inventory_number": "NEW-001",
            "name": "Тестовая",
            "species": str(self.species.id),
            "breed": str(self.breed.id),
            "sex": "female",
            "date_of_birth": "2024-03-15",
        })
        assert resp.status_code == 201
        assert resp.json()["inventory_number"] == "NEW-001"

    def test_tenant_isolation(self):
        other_tenant = TenantFactory(name="Другое хозяйство")
        AnimalFactory(tenant=other_tenant, species=self.species, breed=self.breed)
        resp = self.client.get("/api/animals/")
        assert resp.json()["count"] == 0

    def test_filter_by_status(self):
        AnimalFactory(tenant=self.tenant, species=self.species, breed=self.breed, status="active")
        AnimalFactory(tenant=self.tenant, species=self.species, breed=self.breed, status="culled")
        resp = self.client.get("/api/animals/?status=active")
        assert resp.json()["count"] == 1

    def test_search_by_name(self):
        AnimalFactory(tenant=self.tenant, species=self.species, breed=self.breed, name="Белка")
        AnimalFactory(tenant=self.tenant, species=self.species, breed=self.breed, name="Стрелка")
        resp = self.client.get("/api/animals/?search=Белка")
        assert resp.json()["count"] == 1

    def test_viewer_can_read(self):
        viewer = UserFactory(role="viewer", tenant=self.tenant)
        self.client.force_authenticate(user=viewer)
        animal = AnimalFactory(tenant=self.tenant, species=self.species, breed=self.breed)
        resp = self.client.get("/api/animals/")
        assert resp.status_code == 200
        assert [a["id"] for a in resp.json()["results"]] == [str(animal.pk)]
        # чтение разрешено, запись — нет
        assert self.client.post("/api/animals/", {"inventory_number": "X"}).status_code == 403

    def test_species_endpoint(self):
        resp = self.client.get("/api/species/")
        assert resp.status_code == 200
        assert len(resp.json()) >= 1

    def test_breeds_endpoint(self):
        resp = self.client.get("/api/breeds/")
        assert resp.status_code == 200
        body = resp.json()
        rows = body["results"] if isinstance(body, dict) else body
        assert "Романовская" in {b["name"] for b in rows}


@pytest.mark.django_db
class TestGroupAPI:
    def setup_method(self):
        self.client = APIClient()
        self.tenant = TenantFactory()
        self.admin = UserFactory(role="admin", tenant=self.tenant)
        self.client.force_authenticate(user=self.admin)

    def test_list_groups(self):
        species = SpeciesFactory()
        loc = LocationFactory(tenant=self.tenant)
        HousingGroupFactory(tenant=self.tenant, species=species, location=loc)
        resp = self.client.get("/api/groups/")
        assert resp.status_code == 200
        assert resp.json()["count"] == 1

    def test_create_group(self):
        species = SpeciesFactory()
        loc = LocationFactory(tenant=self.tenant)
        resp = self.client.post("/api/groups/", {
            "name": "Новая группа",
            "location": str(loc.id),
            "species": str(species.id),
        })
        assert resp.status_code == 201
