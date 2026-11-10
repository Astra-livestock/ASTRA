import factory

from apps.accounts.models import Tenant, User


class TenantFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Tenant

    name = factory.Sequence(lambda n: f"Хозяйство #{n}")
    species_modules = ["species_mrs"]
    is_active = True
    maintenance_mode = False


class UserFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = User

    email = factory.Sequence(lambda n: f"user{n}@farm.local")
    first_name = "Тест"
    last_name = "Тестов"
    # Минимальные права по умолчанию (.full-review T-L2): тест, забывший указать
    # роль, не должен незаметно проходить с правами администратора.
    role = "viewer"
    tenant = factory.SubFactory(TenantFactory)
    is_active = True
    password = factory.PostGenerationMethodCall("set_password", "testpass1234")
