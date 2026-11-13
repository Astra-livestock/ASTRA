"""Веб-страницы финансов: дашборд, журналы затрат и выручки, партии, калькулятор."""
from datetime import date
from decimal import Decimal

import pytest
from django.urls import reverse

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.tests.factories import AnimalFactory, HousingGroupFactory
from apps.finance.models import CostCategory, CostCenter, CostEntry, ProductionBatch, RevenueEntry
from apps.finance.services import ensure_defaults, record_revenue

TODAY = date.today().isoformat()


@pytest.fixture
def tenant(db):
    t = TenantFactory(default_currency="RUB")
    ensure_defaults(t)
    return t


@pytest.fixture
def accountant(client, tenant):
    user = UserFactory(role="accountant", tenant=tenant)
    client.force_login(user)
    return user


@pytest.fixture
def no_tenant_client(client, db):
    client.force_login(UserFactory(role="admin", tenant=None))
    return client


@pytest.fixture
def batch(tenant):
    return ProductionBatch.objects.create(
        tenant=tenant, code="B-1", name="Откорм-1", batch_type=ProductionBatch.BatchType.OTHER,
        start_date=date.today())


def _cost_payload(tenant, **extra):
    data = {"category": str(CostCategory.objects.get(tenant=tenant, code="FEED").pk),
            "event_date": TODAY, "amount": "1500.50", "description": "Сено"}
    data.update(extra)
    return data


@pytest.mark.django_db
class TestFinanceWebViews:
    def test_dashboard(self, client, accountant, tenant):
        record_revenue(tenant=tenant, source=RevenueEntry.Source.OTHER, amount=Decimal("10"),
                       currency="RUB", event_date=date.today())
        resp = client.get(reverse("finance_dashboard"), {"from": "bad", "to": "date"})
        assert resp.status_code == 200
        assert resp.context["summary"] is not None

    def test_pages_without_tenant(self, no_tenant_client):
        c = no_tenant_client
        assert c.get(reverse("finance_dashboard")).context["tenant"] is None
        assert c.get(reverse("cost_entry_list")).status_code == 200
        assert c.get(reverse("revenue_entry_list")).status_code == 200
        assert c.get(reverse("batch_list")).status_code == 200
        assert c.get(reverse("cost_calculator")).context["result"] is None
        for name in ("cost_entry_create", "revenue_entry_create", "batch_create"):
            assert c.get(reverse(name)).status_code == 302

    def test_create_cost_with_links_and_list_csv(self, client, accountant, tenant, batch):
        group = HousingGroupFactory(tenant=tenant)
        animal = AnimalFactory(tenant=tenant)
        center = CostCenter.objects.get(tenant=tenant, code="FARM")
        assert client.get(reverse("cost_entry_create")).status_code == 200
        resp = client.post(reverse("cost_entry_create"), _cost_payload(
            tenant, cost_center=str(center.pk), target_animal=str(animal.pk),
            target_group=str(group.pk), production_batch=str(batch.pk)))
        assert resp.status_code == 302
        entry = CostEntry.objects.get(tenant=tenant)
        assert entry.amount == Decimal("1500.50")
        assert entry.target_animal == animal and entry.production_batch == batch

        assert client.get(reverse("cost_entry_list")).status_code == 200
        csv = client.get(reverse("cost_entry_list"), {"format": "csv"})
        assert csv.status_code == 200
        body = b"".join(csv.streaming_content) if csv.streaming else csv.content
        assert "1500.50" in body.decode("utf-8-sig")

    def test_create_cost_invalid_amount(self, client, accountant, tenant):
        resp = client.post(reverse("cost_entry_create"), _cost_payload(tenant, amount="abc"))
        assert resp.status_code == 200
        assert not CostEntry.objects.exists()

    def test_cost_correction(self, client, accountant, tenant):
        client.post(reverse("cost_entry_create"), _cost_payload(tenant))
        entry = CostEntry.objects.get(tenant=tenant)
        url = reverse("cost_correction", args=[entry.pk])
        assert client.get(url).status_code == 302
        client.post(url, {"new_amount": "1000", "reason": ""})
        assert CostEntry.objects.filter(tenant=tenant, corrects=entry).exists()
        effective = CostEntry.objects.get(tenant=tenant, is_effective=True)
        bad = client.post(reverse("cost_correction", args=[effective.pk]), {"new_amount": "x"})
        assert bad.status_code == 302

    def test_revenue_create_and_list(self, client, accountant, tenant):
        assert client.get(reverse("revenue_entry_create")).status_code == 200
        resp = client.post(reverse("revenue_entry_create"), {
            "event_date": TODAY, "amount": "2500", "source": RevenueEntry.Source.OTHER,
            "quantity": "10", "unit": "кг"})
        assert resp.status_code == 302
        assert RevenueEntry.objects.filter(tenant=tenant, amount=Decimal("2500")).exists()
        assert client.get(reverse("revenue_entry_list")).status_code == 200
        assert client.get(reverse("revenue_entry_list"), {"format": "csv"}).status_code == 200
        bad = client.post(reverse("revenue_entry_create"), {"event_date": "not-a-date", "amount": "1"})
        assert bad.status_code == 200

    def test_batch_create_detail(self, client, accountant, tenant):
        assert client.get(reverse("batch_create")).status_code == 200
        resp = client.post(reverse("batch_create"), {
            "code": "L-2026", "name": "Лактация", "batch_type": ProductionBatch.BatchType.OTHER,
            "start_date": TODAY, "end_date": TODAY})
        assert resp.status_code == 302
        batch = ProductionBatch.objects.get(code="L-2026")
        assert batch.end_date == date.today()
        assert client.get(reverse("batch_list")).status_code == 200
        assert client.get(reverse("batch_detail", args=[batch.pk])).status_code == 200
        missing = client.post(reverse("batch_create"), {"code": "", "name": ""})
        assert missing.status_code == 200
        assert ProductionBatch.objects.count() == 1

    def test_cost_calculator(self, client, accountant, tenant, batch):
        group = HousingGroupFactory(tenant=tenant)
        animal = AnimalFactory(tenant=tenant)
        url = reverse("cost_calculator")
        for kind, obj in (("animal", animal), ("group", group), ("batch", batch)):
            resp = client.get(url, {"type": kind, "id": str(obj.pk)})
            assert resp.status_code == 200
            assert resp.context["result"] is not None, kind
        other = client.get(url, {"type": "group", "id": "00000000-0000-0000-0000-000000000000"})
        assert other.context["result"] is None
        unknown = client.get(url, {"type": "planet", "id": str(group.pk)})
        assert unknown.context["result"] is None
