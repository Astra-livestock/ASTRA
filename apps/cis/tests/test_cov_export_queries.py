"""Выгрузки в гос-системы без построчных запросов идентификаторов (T-25, F-022 аудита).

Число SQL-запросов не зависит от числа животных и событий; значения и выбор
основного идентификатора (порядок модели AnimalIdentifier) не меняются.
"""
from datetime import date, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.tests.factories import TenantFactory
from apps.cis.adapters.factory import get_adapter
from apps.core.models import AnimalIdentifier
from apps.core.tests.factories import AnimalFactory
from apps.veterinary.models import VeterinaryAction

pytestmark = pytest.mark.django_db
COUNTRIES = ["RU", "KZ", "BY", "UZ", "KG"]
TODAY = date.today()


def _farm(n):
    tenant = TenantFactory()
    for i in range(n):
        animal = AnimalFactory(tenant=tenant)
        if i % 3 == 0:
            pass  # без меток
        elif i % 3 == 1:
            AnimalIdentifier.objects.create(tenant=tenant, animal=animal, identifier_type="ear_tag", value=f"E{i}",
                                            applied_at=TODAY)
        else:  # несколько меток: неактивная, две обычные разной даты и основная
            def ident(**kw):
                return AnimalIdentifier.objects.create(tenant=tenant, **kw)
            ident(animal=animal, identifier_type="rfid", value=f"R{i}old", is_active=False, applied_at=TODAY)
            ident(animal=animal, identifier_type="ear_tag", value=f"E{i}a", applied_at=TODAY - timedelta(days=9))
            ident(animal=animal, identifier_type="rfid", value=f"R{i}", applied_at=TODAY - timedelta(days=2))
            ident(animal=animal, identifier_type="uin", value=f"U{i}", is_primary=True, applied_at=TODAY - timedelta(days=30))
        VeterinaryAction.objects.create(tenant=tenant, animal=animal, event_date=TODAY,
                                        action_type="examination", dose="1")
    return tenant


def _expected_identifier(animal, types):
    qs = animal.identifiers.filter(is_active=True)
    if types:
        qs = qs.filter(identifier_type__in=types)
    first = qs.first()
    return first.value if first else ""


def _export(country, tenant):
    adapter = get_adapter(country)
    reg = adapter.build_animal_registry(tenant=tenant)
    vet = adapter.build_vet_events(tenant=tenant, period_from=TODAY - timedelta(days=1), period_to=TODAY)
    return reg, vet


@pytest.mark.parametrize("country", COUNTRIES)
def test_query_count_does_not_grow_with_rows(country):
    small, big = _farm(2), _farm(12)
    with CaptureQueriesContext(connection) as q_small:
        _export(country, small)
    with CaptureQueriesContext(connection) as q_big:
        reg, vet = _export(country, big)
    assert len(q_big) == len(q_small), [q["sql"][:120] for q in q_big]
    assert len(reg.rows) == 12 and len(vet.rows) == 12


TYPES = {
    "RU": ("uin",),
    "KZ": ("ear_tag", "rfid", "microchip"),
    "BY": ("ear_tag", "rfid", "microchip"),
    "UZ": None,
    "KG": None,
}
VET_TYPES = {"KZ": ("ear_tag", "rfid"), "BY": ("ear_tag", "rfid"), "UZ": None, "KG": None}


@pytest.mark.parametrize("country", COUNTRIES)
def test_identifier_choice_matches_model_ordering(country):
    tenant = _farm(6)
    reg, vet = _export(country, tenant)
    from apps.core.models import Animal

    animals = {a.inventory_number: a for a in Animal.objects.filter(tenant=tenant)}
    inv_col = reg.headers.index("inventory_number") if "inventory_number" in reg.headers else reg.headers.index("inv_number")
    for row in reg.rows:
        assert row[0] == _expected_identifier(animals[row[inv_col]], TYPES[country])
    if country in VET_TYPES:
        expected = sorted(_expected_identifier(a, VET_TYPES[country]) for a in animals.values())
        assert sorted(r[1] for r in vet.rows) == expected
