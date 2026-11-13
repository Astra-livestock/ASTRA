"""
Сквозной сценарий через веб-интерфейс: склад, корм и поставщик → приход →
выдача → рацион → назначение группе → кормление → отчёт; плюс ошибки ввода
и страницы без хозяйства.
"""
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

import pytest
from django.urls import reverse

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.tests.factories import AnimalFactory, HousingGroupFactory
from apps.feed.models import FeedBatch, FeedItem, FeedStockMovement, FeedSupplier, FeedWarehouse
from apps.rations.models import FeedingRecord, Ration, RationAssignment, RationLine

TODAY = date.today()


@pytest.fixture
def tenant(db):
    return TenantFactory(default_currency="RUB")


@pytest.fixture
def zootech(client, tenant):
    client.force_login(UserFactory(role="zootech", tenant=tenant))
    return client


@pytest.fixture
def no_tenant(client, db):
    client.force_login(UserFactory(role="admin", tenant=None))
    return client


@pytest.fixture
def group(tenant):
    g = HousingGroupFactory(tenant=tenant)
    for _ in range(3):
        AnimalFactory(tenant=tenant, current_group=g, species=g.species)
    return g


def _stocked(client, tenant, qty="500"):
    """Склад, корм и поставщик через веб + приход."""
    client.post(reverse("feed_warehouse_create"), {"name": "Сенник"})
    client.post(reverse("feed_item_create"), {"sku": "HAY-1", "name": "Сено", "unit": "kg"})
    client.post(reverse("feed_supplier_create"), {"name": "Агро", "rating": "9"})
    wh = FeedWarehouse.objects.get(tenant=tenant)
    item = FeedItem.objects.get(tenant=tenant)
    supplier = FeedSupplier.objects.get(tenant=tenant)
    resp = client.post(reverse("feed_purchase"), {
        "feed_item": item.pk, "warehouse": wh.pk, "quantity": qty, "unit_cost": "12.5",
        "batch_number": "P-1", "supplier": supplier.pk,
        "manufactured_at": (TODAY - timedelta(days=10)).isoformat(),
        "expires_at": (TODAY + timedelta(days=5)).isoformat()})
    assert resp.status_code == 302
    return wh, item, supplier


@pytest.mark.django_db
class TestFeedWeb:
    def test_full_stock_flow(self, zootech, tenant, group):
        wh, item, supplier = _stocked(zootech, tenant)
        assert supplier.rating == 5  # ограничено 0–5
        assert FeedBatch.objects.filter(tenant=tenant, batch_number="P-1").exists()
        for name in ("feed_dashboard", "feed_item_list", "feed_batch_list", "feed_movement_list",
                     "feed_horizon", "feed_warehouse_list", "feed_supplier_list", "feed_issue",
                     "feed_purchase", "feed_item_create", "feed_warehouse_create",
                     "feed_supplier_create"):
            assert zootech.get(reverse(name)).status_code == 200, name

        resp = zootech.post(reverse("feed_issue"), {
            "feed_item": item.pk, "warehouse": wh.pk, "quantity": "40", "group": group.pk,
            "note": "утро"})
        assert resp.status_code == 302
        assert FeedStockMovement.objects.filter(tenant=tenant, movement_type="issue").exists()
        csv = zootech.get(reverse("feed_movement_list"), {"format": "csv"})
        assert csv.status_code == 200

        detail = reverse("feed_supplier_detail", args=[supplier.pk])
        assert zootech.get(detail).status_code == 200
        lst = zootech.get(reverse("feed_supplier_list"), {"status": "active", "q": "Агро"})
        assert len(lst.context["suppliers"]) == 1

    def test_supplier_update(self, zootech, tenant):
        supplier = FeedSupplier.objects.create(tenant=tenant, name="Old")
        url = reverse("feed_supplier_update", args=[supplier.pk])
        assert zootech.get(url).status_code == 200
        zootech.post(url, {"name": "New", "rating": "x", "status": "blocked"})
        supplier.refresh_from_db()
        assert (supplier.name, supplier.rating, supplier.status) == ("New", 0, "blocked")

    def test_input_errors(self, zootech, tenant, group):
        wh, item, _ = _stocked(zootech, tenant, qty="10")
        assert zootech.post(reverse("feed_item_create"), {"sku": "", "name": ""}).status_code == 302
        dup = zootech.post(reverse("feed_item_create"), {"sku": "HAY-1", "name": "Сено"})
        assert dup.status_code == 302 and FeedItem.objects.filter(tenant=tenant).count() == 1
        assert zootech.post(reverse("feed_warehouse_create"), {"name": ""}).status_code == 302
        assert zootech.post(reverse("feed_supplier_create"), {"name": ""}).status_code == 302

        bad_qty = zootech.post(reverse("feed_purchase"), {
            "feed_item": item.pk, "warehouse": wh.pk, "quantity": "abc"})
        assert bad_qty.status_code == 200
        bad_date = zootech.post(reverse("feed_purchase"), {
            "feed_item": item.pk, "warehouse": wh.pk, "quantity": "5", "expires_at": "31.12"})
        assert bad_date.status_code == 200
        too_much = zootech.post(reverse("feed_issue"), {
            "feed_item": item.pk, "warehouse": wh.pk, "quantity": "1000"})
        assert too_much.status_code == 200
        nan = zootech.post(reverse("feed_issue"), {
            "feed_item": item.pk, "warehouse": wh.pk, "quantity": "abc"})
        assert nan.status_code == 200
        with mock.patch("apps.feed.web_views.fifo_issue", side_effect=RuntimeError("boom")):
            boom = zootech.post(reverse("feed_issue"), {
                "feed_item": item.pk, "warehouse": wh.pk, "quantity": "1"})
        assert boom.status_code == 200

    def test_pages_without_tenant(self, no_tenant):
        assert no_tenant.get(reverse("feed_dashboard")).context["tenant"] is None
        assert no_tenant.get(reverse("feed_supplier_list")).context["suppliers"] == []
        assert no_tenant.get(reverse("feed_warehouse_list")).context["warehouses"] == []
        for name in ("feed_item_create", "feed_purchase", "feed_issue", "feed_warehouse_create",
                     "feed_supplier_create", "ration_create", "ration_assign"):
            assert no_tenant.get(reverse(name)).status_code == 302, name


@pytest.mark.django_db
class TestRationsWeb:
    def test_ration_to_feeding_and_report(self, zootech, tenant, group):
        wh, item, _ = _stocked(zootech, tenant)
        assert zootech.get(reverse("ration_create")).status_code == 200
        zootech.post(reverse("ration_create"), {
            "name": "Зимний", "target_species": group.species.pk, "description": "сено"})
        ration = Ration.objects.get(tenant=tenant)
        detail = reverse("ration_detail", args=[ration.pk])
        assert zootech.get(detail).status_code == 200

        add = reverse("ration_line_add", args=[ration.pk])
        assert zootech.get(add).status_code == 302
        zootech.post(add, {"feed_item": item.pk, "quantity_per_head_per_day": "2.5"})
        zootech.post(add, {"feed_item": item.pk, "quantity_per_head_per_day": "3"})  # обновление
        assert RationLine.objects.get(ration=ration).quantity_per_head_per_day == Decimal("3")
        zootech.post(add, {"feed_item": item.pk, "quantity_per_head_per_day": "-1"})
        zootech.post(add, {"feed_item": item.pk, "quantity_per_head_per_day": "abc"})

        assert zootech.get(reverse("ration_assign")).status_code == 200
        zootech.post(reverse("ration_assign"), {
            "ration": ration.pk, "housing_group": group.pk, "start_date": TODAY.isoformat(),
            "end_date": (TODAY + timedelta(days=30)).isoformat(), "head_count_override": "3"})
        assignment = RationAssignment.objects.get(tenant=tenant)
        assert zootech.get(reverse("ration_assign_list")).status_code == 200
        bad = zootech.post(reverse("ration_assign"), {
            "ration": ration.pk, "housing_group": group.pk, "start_date": "x"})
        assert bad.status_code == 200

        feed_url = reverse("feeding_create", args=[assignment.pk])
        assert zootech.get(feed_url).status_code == 200
        ok = zootech.post(feed_url, {"warehouse": wh.pk, "fed_at": TODAY.isoformat(),
                                     "head_count": "3", "days": "2"})
        assert ok.status_code == 302
        assert FeedingRecord.objects.filter(tenant=tenant).exists()
        short = zootech.post(feed_url, {"warehouse": wh.pk, "days": "500"})
        assert short.status_code == 200
        nan = zootech.post(feed_url, {"warehouse": wh.pk, "days": "x"})
        assert nan.status_code == 200

        report = zootech.get(reverse("feeding_report"), {"from": TODAY.isoformat(), "to": "bad"})
        assert report.status_code == 200
        assert zootech.get(reverse("ration_list")).status_code == 200

    def test_create_without_name(self, zootech, tenant):
        assert zootech.post(reverse("ration_create"), {"name": ""}).status_code == 302
        assert not Ration.objects.exists()
