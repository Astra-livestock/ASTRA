"""
Регрессии N+1 (.full-review P-H3, T-H8): число SQL-запросов на списках
не должно расти вместе с числом строк.
"""
from datetime import date

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from apps.accounts.tests.factories import UserFactory
from apps.core.tests.factories import AnimalFactory, HousingGroupFactory
from apps.events.models import TransferRecord, WeighingRecord
from apps.veterinary.models import VeterinaryAction


def _fill(user, n):
    group_a = HousingGroupFactory(tenant=user.tenant)
    group_b = HousingGroupFactory(tenant=user.tenant)
    for _ in range(n):
        HousingGroupFactory(tenant=user.tenant)
    for _ in range(n):
        animal = AnimalFactory(tenant=user.tenant, current_group=group_a)
        WeighingRecord.objects.create(animal=animal, event_date=date.today(), weight=40,
                                      tenant=user.tenant, recorded_by=user)
        TransferRecord.objects.create(animal=animal, event_date=date.today(), from_group=group_a,
                                      to_group=group_b, tenant=user.tenant, recorded_by=user)
        VeterinaryAction.objects.create(animal=animal, event_date=date.today(), action_type="inspection",
                                        tenant=user.tenant, recorded_by=user)


def _count(client, url):
    with CaptureQueriesContext(connection) as ctx:
        resp = client.get(url)
    assert resp.status_code == 200, (url, resp.status_code)
    return len(ctx.captured_queries)


API_URLS = ["/api/animals/", "/api/weighings/", "/api/transfers/", "/api/vet-actions/", "/api/groups/"]
WEB_URLS = ["/", "/animals/", "/weighings/", "/transfers/", "/vet/", "/groups/", "/analytics/health/", "/breeds/"]


@pytest.mark.django_db
@pytest.mark.parametrize("url", API_URLS + WEB_URLS)
def test_list_query_count_does_not_grow_with_rows(url):
    user = UserFactory(role="admin")
    if url.startswith("/api/"):
        client = APIClient()
        client.force_authenticate(user=user)
    else:
        client = Client()
        client.force_login(user)

    _fill(user, 3)
    small = _count(client, url)
    _fill(user, 12)
    large = _count(client, url)
    assert large <= small, f"{url}: {small} запросов на 3 записи, {large} — на 15 (N+1)"
