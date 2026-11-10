"""Фабрики событий учёта (.full-review T-L2): животное и запись — одного хозяйства."""
from datetime import date

import factory

from apps.accounts.tests.factories import UserFactory
from apps.core.tests.factories import AnimalFactory, HousingGroupFactory
from apps.events.models import CullingDecision, TransferRecord, WeighingRecord


class _EventFactory(factory.django.DjangoModelFactory):
    class Meta:
        abstract = True

    animal = factory.SubFactory(AnimalFactory)
    tenant = factory.SelfAttribute("animal.tenant")
    recorded_by = factory.SubFactory(UserFactory, role="zootech", tenant=factory.SelfAttribute("..tenant"))
    event_date = factory.LazyFunction(date.today)


class WeighingRecordFactory(_EventFactory):
    class Meta:
        model = WeighingRecord

    weight = 45


class TransferRecordFactory(_EventFactory):
    class Meta:
        model = TransferRecord

    to_group = factory.SubFactory(
        HousingGroupFactory, tenant=factory.SelfAttribute("..tenant"), species=factory.SelfAttribute("..animal.species"),
    )


class CullingDecisionFactory(_EventFactory):
    class Meta:
        model = CullingDecision

    reason = CullingDecision.CullingReason.AGE
