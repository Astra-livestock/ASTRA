import factory

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.veterinary.models import VetDrug, VeterinaryAction


class VetDrugFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = VetDrug

    name = factory.Sequence(lambda n: f"Препарат {n}")
    active_ingredient = "Ивермектин"
    manufacturer = "Ветфарм"
    withdrawal_period_meat_days = 28
    withdrawal_period_milk_days = 7
    is_active = True
    tenant = factory.SubFactory(TenantFactory)
