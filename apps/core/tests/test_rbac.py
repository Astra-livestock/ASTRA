"""
P0 тесты: RBAC enforcement на write-paths (§5.2).
Проверяем: каждая роль видит только то, что ей разрешено.
"""

from datetime import date

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.tests.factories import AnimalFactory, SpeciesFactory


@pytest.mark.django_db
class TestRBACAnimals:
    """RBAC для /api/animals/."""

    def setup_method(self):
        self.tenant = TenantFactory()
        self.species = SpeciesFactory()
        self.animal = AnimalFactory(tenant=self.tenant, species=self.species)
        self.client = APIClient()

    def _auth(self, role):
        user = UserFactory(tenant=self.tenant, role=role)
        self.client.force_authenticate(user=user)
        return user

    def test_admin_can_read(self):
        self._auth("admin")
        resp = self.client.get("/api/animals/")
        assert resp.status_code == 200

    def test_admin_can_write(self):
        from apps.core.tests.factories import BreedFactory
        self._auth("admin")
        breed = BreedFactory(species=self.species)
        resp = self.client.post("/api/animals/", {
            "inventory_number": "NEW-001",
            "name": "Тест",
            "species": str(self.species.id),
            "breed": str(breed.id),
            "sex": "male",
            "date_of_birth": "2024-06-01",
        }, format="json")
        assert resp.status_code == 201

    def test_viewer_can_read(self):
        self._auth("viewer")
        resp = self.client.get("/api/animals/")
        assert resp.status_code == 200

    def test_viewer_cannot_write(self):
        self._auth("viewer")
        resp = self.client.post("/api/animals/", {
            "inventory_number": "FAIL",
            "species": str(self.species.id),
        }, format="json")
        assert resp.status_code == 403

    def test_vet_can_read_animals(self):
        self._auth("vet")
        resp = self.client.get("/api/animals/")
        assert resp.status_code == 200

    def test_vet_cannot_write_animals(self):
        self._auth("vet")
        resp = self.client.post("/api/animals/", {
            "inventory_number": "FAIL",
        }, format="json")
        assert resp.status_code == 403

    def test_support_cannot_read_animals(self):
        self._auth("support")
        resp = self.client.get("/api/animals/")
        assert resp.status_code == 403

    def test_unauthenticated_denied(self):
        resp = self.client.get("/api/animals/")
        assert resp.status_code == 401


@pytest.mark.django_db
class TestRBACWeighings:
    """RBAC для /api/weighings/."""

    def setup_method(self):
        self.tenant = TenantFactory()
        self.client = APIClient()
        self.animal = AnimalFactory(tenant=self.tenant)

    def _auth(self, role):
        user = UserFactory(tenant=self.tenant, role=role)
        self.client.force_authenticate(user=user)
        return user

    def test_zootech_can_create_weighing(self):
        self._auth("zootech")
        resp = self.client.post("/api/weighings/", {
            "animal": str(self.animal.id),
            "event_date": "2025-03-01",
            "weight": 55.0,
        }, format="json")
        assert resp.status_code == 201

    def test_viewer_cannot_create_weighing(self):
        self._auth("viewer")
        resp = self.client.post("/api/weighings/", {
            "animal": str(self.animal.id),
            "event_date": "2025-03-01",
            "weight": 55.0,
        }, format="json")
        assert resp.status_code == 403

    def test_viewer_can_read_weighings(self):
        self._auth("viewer")
        resp = self.client.get("/api/weighings/")
        assert resp.status_code == 200


@pytest.mark.django_db
class TestRBACVetActions:
    """RBAC для /api/vet-actions/."""

    def setup_method(self):
        self.tenant = TenantFactory()
        self.client = APIClient()
        self.animal = AnimalFactory(tenant=self.tenant)

    def _auth(self, role):
        user = UserFactory(tenant=self.tenant, role=role)
        self.client.force_authenticate(user=user)
        return user

    def test_vet_can_create_action(self):
        self._auth("vet")
        resp = self.client.post("/api/vet-actions/", {
            "animal": str(self.animal.id),
            "event_date": "2025-03-15",
            "action_type": "vaccination",
        }, format="json")
        assert resp.status_code == 201

    def test_zootech_cannot_create_vet_action(self):
        self._auth("zootech")
        resp = self.client.post("/api/vet-actions/", {
            "animal": str(self.animal.id),
            "event_date": "2025-03-15",
            "action_type": "vaccination",
        }, format="json")
        assert resp.status_code == 403

    def test_viewer_can_read_vet_actions(self):
        self._auth("viewer")
        resp = self.client.get("/api/vet-actions/")
        assert resp.status_code == 200


@pytest.mark.django_db
class TestRBACIdentifiers:
    """RBAC для /api/identifiers/."""

    def setup_method(self):
        self.tenant = TenantFactory()
        self.client = APIClient()
        self.animal = AnimalFactory(tenant=self.tenant)

    def _auth(self, role):
        user = UserFactory(tenant=self.tenant, role=role)
        self.client.force_authenticate(user=user)
        return user

    def test_admin_can_create_identifier(self):
        self._auth("admin")
        resp = self.client.post("/api/identifiers/", {
            "animal": str(self.animal.id),
            "identifier_type": "rfid",
            "value": "RU-RFID-001",
            "applied_at": "2025-01-01",
        }, format="json")
        assert resp.status_code == 201

    def test_viewer_cannot_create_identifier(self):
        self._auth("viewer")
        resp = self.client.post("/api/identifiers/", {
            "animal": str(self.animal.id),
            "identifier_type": "rfid",
            "value": "FAIL",
            "applied_at": "2025-01-01",
        }, format="json")
        assert resp.status_code == 403

    def test_viewer_can_read_identifiers(self):
        self._auth("viewer")
        resp = self.client.get("/api/identifiers/")
        assert resp.status_code == 200


@pytest.mark.django_db
class TestImmutableEventViewSetMethods:
    """PUT/PATCH/DELETE на event endpoints → 405."""

    def setup_method(self):
        self.tenant = TenantFactory()
        self.user = UserFactory(tenant=self.tenant, role="admin")
        self.animal = AnimalFactory(tenant=self.tenant)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_put_weighing_returns_405(self):
        from apps.events.models import WeighingRecord
        w = WeighingRecord.objects.create(
            animal=self.animal, event_date=date(2025, 3, 1),
            weight=45.0, recorded_by=self.user, tenant=self.tenant,
        )
        resp = self.client.put(f"/api/weighings/{w.pk}/", {
            "weight": 99.0,
        }, format="json")
        assert resp.status_code == 405

    def test_patch_weighing_returns_405(self):
        from apps.events.models import WeighingRecord
        w = WeighingRecord.objects.create(
            animal=self.animal, event_date=date(2025, 3, 1),
            weight=45.0, recorded_by=self.user, tenant=self.tenant,
        )
        resp = self.client.patch(f"/api/weighings/{w.pk}/", {
            "weight": 99.0,
        }, format="json")
        assert resp.status_code == 405

    def test_delete_weighing_returns_405(self):
        from apps.events.models import WeighingRecord
        w = WeighingRecord.objects.create(
            animal=self.animal, event_date=date(2025, 3, 1),
            weight=45.0, recorded_by=self.user, tenant=self.tenant,
        )
        resp = self.client.delete(f"/api/weighings/{w.pk}/")
        assert resp.status_code == 405
