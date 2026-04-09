"""
P0 тесты: tenant isolation — cross-tenant FK injection (§5.1).
Проверяем: пользователь tenant_A не видит данных tenant_B.
Проверяем: невозможно создать FK на объект другого tenant через API.
"""

from datetime import date

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.tests.factories import (
    AnimalFactory,
    BreedFactory,
    HousingGroupFactory,
    SpeciesFactory,
)


@pytest.mark.django_db
class TestTenantIsolationRead:
    """Tenant A не видит данных Tenant B."""

    def setup_method(self):
        self.species = SpeciesFactory()
        self.tenant_a = TenantFactory()
        self.tenant_b = TenantFactory()
        self.animal_a = AnimalFactory(tenant=self.tenant_a, species=self.species)
        self.animal_b = AnimalFactory(tenant=self.tenant_b, species=self.species)
        self.client = APIClient()

    def test_animals_filtered_by_tenant(self):
        user_a = UserFactory(tenant=self.tenant_a, role="admin")
        self.client.force_authenticate(user=user_a)
        resp = self.client.get("/api/animals/")
        ids = [r["id"] for r in resp.json()["results"]]
        assert str(self.animal_a.id) in ids
        assert str(self.animal_b.id) not in ids

    def test_animal_detail_cross_tenant_404(self):
        user_a = UserFactory(tenant=self.tenant_a, role="admin")
        self.client.force_authenticate(user=user_a)
        resp = self.client.get(f"/api/animals/{self.animal_b.id}/")
        assert resp.status_code == 404

    def test_groups_filtered_by_tenant(self):
        group_a = HousingGroupFactory(tenant=self.tenant_a, species=self.species)
        HousingGroupFactory(tenant=self.tenant_b, species=self.species)
        user_a = UserFactory(tenant=self.tenant_a, role="admin")
        self.client.force_authenticate(user=user_a)

        resp = self.client.get("/api/groups/")
        ids = [r["id"] for r in resp.json()["results"]]
        assert str(group_a.id) in ids
        assert len(ids) == 1

    def test_identifiers_filtered_by_tenant(self):
        from apps.core.models import AnimalIdentifier
        ident_a = AnimalIdentifier.objects.create(
            animal=self.animal_a, identifier_type="rfid",
            value="RFID-A", applied_at=date(2025, 1, 1), tenant=self.tenant_a,
        )
        AnimalIdentifier.objects.create(
            animal=self.animal_b, identifier_type="rfid",
            value="RFID-B", applied_at=date(2025, 1, 1), tenant=self.tenant_b,
        )
        user_a = UserFactory(tenant=self.tenant_a, role="admin")
        self.client.force_authenticate(user=user_a)

        resp = self.client.get("/api/identifiers/")
        ids = [r["id"] for r in resp.json()["results"]]
        assert str(ident_a.id) in ids
        assert len(ids) == 1


@pytest.mark.django_db
class TestTenantIsolationWrite:
    """Невозможно создать cross-tenant FK через API."""

    def setup_method(self):
        self.species = SpeciesFactory()
        self.tenant_a = TenantFactory()
        self.tenant_b = TenantFactory()
        self.user_a = UserFactory(tenant=self.tenant_a, role="admin")
        self.animal_a = AnimalFactory(tenant=self.tenant_a, species=self.species)
        self.animal_b = AnimalFactory(tenant=self.tenant_b, species=self.species)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user_a)

    def test_create_animal_with_cross_tenant_mother_rejected(self):
        """Попытка указать мать из другого tenant."""
        breed = BreedFactory(species=self.species)
        resp = self.client.post("/api/animals/", {
            "inventory_number": "XTEST-001",
            "name": "Тест",
            "species": str(self.species.id),
            "breed": str(breed.id),
            "sex": "female",
            "date_of_birth": "2024-06-01",
            "mother": str(self.animal_b.id),
        }, format="json")
        # Mixin фильтрует queryset — animal_b не в queryset tenant_a
        assert resp.status_code == 400

    def test_create_weighing_with_cross_tenant_animal_rejected(self):
        """Попытка создать взвешивание для животного другого tenant."""
        resp = self.client.post("/api/weighings/", {
            "animal": str(self.animal_b.id),
            "event_date": "2025-03-01",
            "weight": 50.0,
        }, format="json")
        assert resp.status_code == 400

    def test_create_transfer_with_cross_tenant_group_rejected(self):
        """Попытка перевести в группу другого tenant."""
        group_b = HousingGroupFactory(tenant=self.tenant_b, species=self.species)
        resp = self.client.post("/api/transfers/", {
            "animal": str(self.animal_a.id),
            "event_date": "2025-03-01",
            "to_group": str(group_b.id),
        }, format="json")
        assert resp.status_code == 400

    def test_create_identifier_cross_tenant_animal_rejected(self):
        """Попытка создать идентификатор для животного другого tenant."""
        resp = self.client.post("/api/identifiers/", {
            "animal": str(self.animal_b.id),
            "identifier_type": "rfid",
            "value": "CROSS-TENANT-RFID",
            "applied_at": "2025-01-01",
        }, format="json")
        assert resp.status_code == 400


@pytest.mark.django_db
class TestAnimalIdentifierClean:
    """Model-level tenant validation в AnimalIdentifier.clean()."""

    def test_clean_rejects_cross_tenant(self):
        from django.core.exceptions import ValidationError

        from apps.core.models import AnimalIdentifier

        tenant_a = TenantFactory()
        tenant_b = TenantFactory()
        animal_a = AnimalFactory(tenant=tenant_a)

        identifier = AnimalIdentifier(
            animal=animal_a,
            identifier_type="rfid",
            value="CROSS",
            applied_at=date(2025, 1, 1),
            tenant=tenant_b,  # другой tenant!
        )
        with pytest.raises(ValidationError):
            identifier.clean()
