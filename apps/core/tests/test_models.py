from datetime import date

import pytest

from apps.core.models import Animal, AnimalGroupHistory, Breed, HousingGroup, Location, Species

from .factories import (
    AnimalFactory,
    BreedFactory,
    HousingGroupFactory,
    LocationFactory,
    SpeciesFactory,
)


@pytest.mark.django_db
class TestSpeciesBreed:
    def test_create_species(self):
        s = SpeciesFactory(name="Козы", code="goat")
        assert str(s) == "Козы"
        assert s.code == "goat"

    def test_breed_unique_per_species(self):
        s = SpeciesFactory(code="sheep")
        BreedFactory(name="Романовская", species=s)
        with pytest.raises(Exception):
            BreedFactory(name="Романовская", species=s)

    def test_breed_same_name_different_species(self):
        s1 = SpeciesFactory(name="Овцы", code="sheep")
        s2 = SpeciesFactory(name="Козы", code="goat")
        b1 = BreedFactory(name="Горная", species=s1)
        b2 = BreedFactory(name="Горная", species=s2)
        assert b1.pk != b2.pk


@pytest.mark.django_db
class TestAnimal:
    def test_create_animal(self):
        a = AnimalFactory(inventory_number="OV-001", name="Белка")
        assert str(a) == "Белка (Овцы)"
        assert a.status == "active"

    def test_animal_no_name(self):
        a = AnimalFactory(name="")
        assert a.inventory_number in str(a)

    def test_unique_inventory_per_tenant(self):
        a1 = AnimalFactory(inventory_number="DUP-001")
        with pytest.raises(Exception):
            AnimalFactory(inventory_number="DUP-001", tenant=a1.tenant)

    def test_inventory_ok_different_tenants(self):
        from apps.accounts.tests.factories import TenantFactory
        t1 = TenantFactory(name="Ферма 1")
        t2 = TenantFactory(name="Ферма 2")
        a1 = AnimalFactory(inventory_number="SAME-001", tenant=t1)
        a2 = AnimalFactory(inventory_number="SAME-001", tenant=t2)
        assert a1.pk != a2.pk

    def test_animal_history_tracked(self):
        a = AnimalFactory()
        a.status = "sick"
        a.save()
        assert a.history.count() == 2  # create + update


@pytest.mark.django_db
class TestAnimalGroupHistory:
    def test_immutable_no_update(self):
        from apps.accounts.tests.factories import TenantFactory, UserFactory
        tenant = TenantFactory()
        animal = AnimalFactory(tenant=tenant)
        g1 = HousingGroupFactory(tenant=tenant, species=animal.species)
        g2 = HousingGroupFactory(tenant=tenant, species=animal.species)
        user = UserFactory(tenant=tenant)

        h = AnimalGroupHistory.objects.create(
            animal=animal, from_group=g1, to_group=g2,
            moved_by=user, tenant=tenant,
        )
        h.to_group = g1
        with pytest.raises(ValueError, match="immutable"):
            h.save()

    def test_immutable_no_delete(self):
        from apps.accounts.tests.factories import TenantFactory, UserFactory
        tenant = TenantFactory()
        animal = AnimalFactory(tenant=tenant)
        g = HousingGroupFactory(tenant=tenant, species=animal.species)
        user = UserFactory(tenant=tenant)

        h = AnimalGroupHistory.objects.create(
            animal=animal, to_group=g, moved_by=user, tenant=tenant,
        )
        with pytest.raises(ValueError, match="immutable"):
            h.delete()


@pytest.mark.django_db
class TestHousingGroup:
    def test_create_group(self):
        g = HousingGroupFactory(name="Маточник", capacity=50)
        assert str(g) == "Маточник"
        assert g.capacity == 50
