"""Фабрики интеграции (T-L2)."""
import factory

from apps.accounts.tests.factories import TenantFactory
from apps.integration.models import OutboxEvent


class OutboxEventFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = OutboxEvent

    tenant = factory.SubFactory(TenantFactory)
    event_type = "weighing.created"
    payload = factory.LazyFunction(dict)
