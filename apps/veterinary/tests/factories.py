import factory

from apps.accounts.tests.factories import TenantFactory
from apps.veterinary.models import VetDrug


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


class VeterinaryActionFactory(factory.django.DjangoModelFactory):
    """Ветеринарное действие (T-L2): животное, препарат и запись — одного хозяйства."""

    class Meta:
        model = "veterinary.VeterinaryAction"

    animal = factory.SubFactory("apps.core.tests.factories.AnimalFactory")
    tenant = factory.SelfAttribute("animal.tenant")
    recorded_by = factory.SubFactory("apps.accounts.tests.factories.UserFactory", role="vet",
                                     tenant=factory.SelfAttribute("..tenant"))
    event_date = factory.LazyFunction(__import__("datetime").date.today)
    action_type = "inspection"


class VetScheduleFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "veterinary.VetSchedule"

    animal = factory.SubFactory("apps.core.tests.factories.AnimalFactory")
    tenant = factory.SelfAttribute("animal.tenant")
    action_type = "vaccination"
    scheduled_date = factory.LazyFunction(__import__("datetime").date.today)
