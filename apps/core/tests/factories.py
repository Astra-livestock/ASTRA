import uuid
from datetime import date

import factory

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.models import Animal, Breed, HousingGroup, Location, Species


class SpeciesFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Species
        django_get_or_create = ("code",)

    name = "Овцы"
    code = "sheep"


class BreedFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Breed

    name = factory.Sequence(lambda n: f"Порода {n}")
    species = factory.SubFactory(SpeciesFactory)


class LocationFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Location

    name = factory.Sequence(lambda n: f"Локация {n}")
    tenant = factory.SubFactory(TenantFactory)
    type = "building"


class HousingGroupFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = HousingGroup

    name = factory.Sequence(lambda n: f"Группа {n}")
    location = factory.SubFactory(LocationFactory)
    species = factory.SubFactory(SpeciesFactory)
    tenant = factory.LazyAttribute(lambda o: o.location.tenant)


class AnimalFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Animal

    inventory_number = factory.Sequence(lambda n: f"INV-{n:05d}")
    name = factory.Sequence(lambda n: f"Животное {n}")
    species = factory.SubFactory(SpeciesFactory)
    breed = factory.SubFactory(BreedFactory, species=factory.SelfAttribute("..species"))
    sex = "female"
    date_of_birth = date(2024, 1, 15)
    status = "active"
    tenant = factory.SubFactory(TenantFactory)
