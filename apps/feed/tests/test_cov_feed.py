"""
Корма, оставшиеся ветки: перемещение между складами с парным приходом,
пересчёт остатка из движений, FIFO по нескольким партиям, проверки
движений, подписи моделей и API движений и прогноза запаса.
"""
import uuid
from datetime import date
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.feed.models import FeedBatch, FeedItem, FeedStockBalance, FeedStockMovement, FeedSupplier, FeedWarehouse
from apps.feed.services import FeedStockService, IssueRequest, fifo_issue, record_purchase

pytestmark = pytest.mark.django_db
TODAY = date.today()


@pytest.fixture
def stock():
    tenant = TenantFactory()
    item = FeedItem.objects.create(sku="HAY", name="Сено", feed_type=FeedItem.FeedType.GRAIN,
                                   unit=FeedItem.Unit.KG, tenant=tenant)
    supplier = FeedSupplier.objects.create(name="Агро", tenant=tenant)
    main, field = (FeedWarehouse.objects.create(name=n, tenant=tenant) for n in ("Главный", "Полевой"))
    batch = FeedBatch.objects.create(feed_item=item, supplier=supplier, batch_number="B-1", tenant=tenant,
                                     initial_quantity=Decimal("100"))
    user = UserFactory(role="zootech", tenant=tenant)
    record_purchase(batch=batch, warehouse=main, quantity=Decimal("100"), unit="kg", user=user)
    return SimpleStock(tenant, item, supplier, main, field, batch, user)


class SimpleStock:
    def __init__(self, tenant, item, supplier, main, field, batch, user):
        self.tenant, self.item, self.supplier, self.main, self.field, self.batch, self.user = (
            tenant, item, supplier, main, field, batch, user)


def movement(stock, kind, quantity, **kw):
    return FeedStockMovement.objects.create(
        idempotency_key=uuid.uuid4(), movement_type=kind, batch=stock.batch, warehouse=kw.pop("warehouse", stock.main),
        quantity=Decimal(quantity), unit="kg", movement_date=TODAY, tenant=stock.tenant, recorded_by=stock.user, **kw)


def balance(stock, warehouse):
    return FeedStockBalance.objects.get(batch=stock.batch, warehouse=warehouse).quantity


class TestTransfers:
    def test_transfer_creates_paired_inflow(self, stock):
        out = movement(stock, "transfer_out", "30", destination_warehouse=stock.field)
        FeedStockService.apply_movement(out)
        assert balance(stock, stock.main) == 70 and balance(stock, stock.field) == 30
        pair = FeedStockMovement.objects.get(movement_type="transfer_in")
        out.refresh_from_db()
        assert pair.correlation_uuid == out.correlation_uuid is not None

    def test_transfer_without_destination_moves_nothing(self, stock):
        out = FeedStockMovement(movement_type="transfer_out", destination_warehouse=None)
        FeedStockService._create_transfer_in_pair(out)
        assert not FeedStockMovement.objects.filter(movement_type="transfer_in").exists()

    def test_outflow_over_stock(self, stock):
        with pytest.raises(ValidationError, match="Недостаточно"):
            FeedStockService.apply_movement(movement(stock, "writeoff", "500"))

    def test_recompute_balance(self, stock):
        movement(stock, "issue", "20")
        movement(stock, "adjust", "5")
        FeedStockBalance.objects.filter(batch=stock.batch).update(quantity=0)
        assert FeedStockService.recompute_balance(stock.batch, stock.main).quantity == 85


class TestFifo:
    def test_two_batches_and_zero_quantity(self, stock):
        second = FeedBatch.objects.create(feed_item=stock.item, batch_number="B-2", tenant=stock.tenant,
                                          initial_quantity=Decimal("50"))
        record_purchase(batch=second, warehouse=stock.main, quantity=Decimal("50"), unit="kg", user=stock.user)
        issued = fifo_issue(IssueRequest(feed_item=stock.item, warehouse=stock.main, quantity=Decimal("60"),
                                         movement_date=TODAY, user=stock.user))
        assert len(issued) == 1 and issued[0].quantity == 60
        with pytest.raises(ValidationError):
            fifo_issue(IssueRequest(feed_item=stock.item, warehouse=stock.main, quantity=Decimal("0"),
                                    movement_date=TODAY))


class TestModels:
    def test_labels(self, stock):
        move = FeedStockMovement.objects.filter(batch=stock.batch).first()
        bal = FeedStockBalance.objects.get(batch=stock.batch)
        texts = [str(stock.item), str(stock.supplier), str(stock.main), str(stock.batch), str(move), str(bal)]
        assert "Сено (HAY)" in texts and all(texts)

    def test_supplier_without_deliveries(self, stock):
        assert FeedSupplier.objects.create(name="Новый", tenant=stock.tenant).last_delivery_date() is None

    @pytest.mark.parametrize(("kw", "error"), [
        ({"quantity": Decimal("0")}, "quantity"),
        ({"destination_warehouse": None}, "destination_warehouse"),
        ({"same": True}, "отличаться"),
    ])
    def test_movement_clean(self, stock, kw, error):
        move = FeedStockMovement(movement_type="transfer_out", batch=stock.batch, warehouse=stock.main,
                                 destination_warehouse=stock.field, quantity=Decimal("1"), tenant=stock.tenant)
        if kw.pop("same", False):
            move.destination_warehouse = stock.main
        for key, value in kw.items():
            setattr(move, key, value)
        with pytest.raises(ValidationError, match=error):
            move.clean()


class TestApi:
    def test_movement_and_horizon(self, stock):
        api = APIClient()
        api.force_authenticate(UserFactory(role="admin", tenant=stock.tenant))
        resp = api.post("/api/feed-movements/", {
            "idempotency_key": str(uuid.uuid4()), "movement_type": "issue", "batch": str(stock.batch.pk),
            "warehouse": str(stock.main.pk), "quantity": "10", "unit": "kg", "movement_date": TODAY.isoformat(),
        }, format="json")
        assert resp.status_code == 201 and balance(stock, stock.main) == 90
        horizon = api.get("/api/feed-balances/horizon/", {"window": "abc"}).json()
        assert horizon["window_days"] == 30 and horizon["items"]
        api.force_authenticate(UserFactory(role="admin", tenant=None))
        assert api.get("/api/feed-balances/horizon/").json() == {"items": []}
