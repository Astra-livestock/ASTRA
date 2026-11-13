"""
Сервисный слой apps.feed: применение движений к балансу, прогноз
"на сколько дней хватит", FIFO-выдача из ближайшей по сроку годности
партии.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone
from django.utils.translation import gettext

from apps.feed.models import (
    FeedBatch,
    FeedItem,
    FeedStockBalance,
    FeedStockMovement,
    FeedWarehouse,
)


class FeedStockService:
    """Применение движений к балансу."""

    @staticmethod
    @transaction.atomic
    def apply_movement(movement: FeedStockMovement) -> FeedStockBalance:
        """
        Обновить баланс одной партии в одном складе с учётом нового movement.
        Должен вызываться в транзакции, в которой создаётся movement.

        Возвращает обновлённый баланс. ValidationError, если расход больше остатка.
        """
        balance, _ = (
            FeedStockBalance.objects
            .select_for_update()
            .get_or_create(
                batch=movement.batch,
                warehouse=movement.warehouse,
                defaults={
                    "tenant": movement.tenant,
                    "quantity": Decimal("0"),
                },
            )
        )

        new_quantity = balance.quantity + movement.signed_quantity()
        if movement.is_outflow and new_quantity < 0:
            raise ValidationError(
                gettext('Недостаточно остатка партии {batch} на складе {warehouse}: остаток {quantity}, требуется списать {quantity2}.').format(batch=movement.batch, warehouse=movement.warehouse, quantity=balance.quantity, quantity2=movement.quantity)
            )

        balance.quantity = new_quantity
        balance.last_movement_at = movement.created_at or timezone.now()
        balance.save(update_fields=["quantity", "last_movement_at"])

        # transfer_out: автоматически создаём transfer_in на destination_warehouse
        # и обновляем dest balance.
        if movement.movement_type == FeedStockMovement.MovementType.TRANSFER_OUT:
            FeedStockService._create_transfer_in_pair(movement)

        return balance

    @staticmethod
    @transaction.atomic
    def _create_transfer_in_pair(out_movement: FeedStockMovement):
        """
        Парный transfer_in для transfer_out.
        Связываем через correlation_uuid.
        """
        if not out_movement.destination_warehouse_id:
            return
        correlation = out_movement.correlation_uuid or uuid.uuid4()
        if not out_movement.correlation_uuid:
            FeedStockMovement.objects.filter(pk=out_movement.pk).update(
                correlation_uuid=correlation
            )

        if out_movement.destination_warehouse is None:
            raise ValueError(gettext("Для перемещения корма не указан склад назначения."))
        in_movement = FeedStockMovement.objects.create(
            idempotency_key=uuid.uuid4(),
            movement_type=FeedStockMovement.MovementType.TRANSFER_IN,
            batch=out_movement.batch,
            warehouse=out_movement.destination_warehouse,
            destination_warehouse=None,
            correlation_uuid=correlation,
            quantity=out_movement.quantity,
            unit=out_movement.unit,
            unit_cost=out_movement.unit_cost,
            total_cost=out_movement.total_cost,
            currency=out_movement.currency,
            movement_date=out_movement.movement_date,
            document_no=out_movement.document_no,
            recorded_by=out_movement.recorded_by,
            tenant=out_movement.tenant,
            note=f"Парный приход к {out_movement.id}",
        )

        balance, _ = (
            FeedStockBalance.objects
            .select_for_update()
            .get_or_create(
                batch=in_movement.batch,
                warehouse=in_movement.warehouse,
                defaults={
                    "tenant": in_movement.tenant,
                    "quantity": Decimal("0"),
                },
            )
        )
        balance.quantity = balance.quantity + in_movement.signed_quantity()
        balance.last_movement_at = in_movement.created_at or timezone.now()
        balance.save(update_fields=["quantity", "last_movement_at"])

    @staticmethod
    @transaction.atomic
    def recompute_balance(batch: FeedBatch, warehouse: FeedWarehouse) -> FeedStockBalance:
        """
        Пересчёт баланса из всех movements (для recovery после сбоя).
        Используется в management-команде recompute_feed_balances.
        """
        movements = FeedStockMovement.objects.filter(
            batch=batch, warehouse=warehouse,
        )
        total = Decimal("0")
        last_at = None
        for m in movements:
            total += m.signed_quantity()
            if last_at is None or (m.created_at and m.created_at > last_at):
                last_at = m.created_at
        balance, _ = FeedStockBalance.objects.update_or_create(
            batch=batch, warehouse=warehouse,
            defaults={
                "quantity": total,
                "last_movement_at": last_at,
                "tenant": batch.tenant,
            },
        )
        return balance


# ---------------------------------------------------------------------------
# Высокоуровневые операции: приход, выдача, FIFO-issue.
# ---------------------------------------------------------------------------

@dataclass
class IssueRequest:
    feed_item: FeedItem
    warehouse: FeedWarehouse
    quantity: Decimal
    movement_date: date
    consumed_by_group_id: uuid.UUID | str | None = None
    consumed_by_animal_id: uuid.UUID | str | None = None
    document_no: str = ""
    note: str = ""
    user: Any = None  # accounts.User или None (фоновые операции)


def record_purchase(*, batch: FeedBatch, warehouse: FeedWarehouse,
                    quantity: Decimal, unit: str, unit_cost: Decimal | None = None,
                    movement_date: date | None = None, document_no: str = "",
                    user=None, idempotency_key: uuid.UUID | None = None) -> FeedStockMovement:
    """Удобная обёртка для прихода."""
    movement_date = movement_date or timezone.localdate()
    total_cost = (Decimal(quantity) * unit_cost).quantize(Decimal("0.01")) if unit_cost else None
    movement = FeedStockMovement(
        idempotency_key=idempotency_key or uuid.uuid4(),
        movement_type=FeedStockMovement.MovementType.PURCHASE,
        batch=batch,
        warehouse=warehouse,
        quantity=Decimal(quantity),
        unit=unit,
        unit_cost=unit_cost,
        total_cost=total_cost,
        currency=batch.currency,
        movement_date=movement_date,
        document_no=document_no,
        recorded_by=user,
        tenant=batch.tenant,
    )
    movement.full_clean(exclude=None)
    movement.save()
    FeedStockService.apply_movement(movement)
    return movement


@transaction.atomic
def fifo_issue(request: IssueRequest) -> list[FeedStockMovement]:
    """
    FIFO-выдача нужного количества с FeedItem из конкретного склада.
    Использует ближайшие по сроку годности (а если срока нет — по дате создания)
    партии. Если корма не хватает — ValidationError.

    Возвращает список созданных issue-движений.
    """
    if request.quantity <= 0:
        raise ValidationError(gettext("Количество выдачи должно быть > 0."))

    balances = (
        FeedStockBalance.objects
        .select_for_update()
        .filter(
            batch__feed_item=request.feed_item,
            warehouse=request.warehouse,
            quantity__gt=0,
        )
        .select_related("batch")
        .order_by(F("batch__expires_at").asc(nulls_last=True), "batch__created_at")
    )

    remaining = Decimal(request.quantity)
    movements: list[FeedStockMovement] = []

    for balance in balances:
        if remaining <= 0:
            break
        take = min(balance.quantity, remaining)
        if take <= 0:
            continue
        if balance.batch.is_quarantined:
            continue
        movement = FeedStockMovement(
            idempotency_key=uuid.uuid4(),
            movement_type=FeedStockMovement.MovementType.ISSUE,
            batch=balance.batch,
            warehouse=request.warehouse,
            quantity=take,
            unit=request.feed_item.unit,
            unit_cost=balance.batch.unit_cost,
            total_cost=(take * balance.batch.unit_cost).quantize(Decimal("0.01")),
            currency=balance.batch.currency,
            movement_date=request.movement_date,
            document_no=request.document_no,
            consumed_by_group_id=request.consumed_by_group_id,
            consumed_by_animal_id=request.consumed_by_animal_id,
            recorded_by=request.user,
            tenant=balance.tenant,
            note=request.note,
        )
        movement.full_clean()
        movement.save()
        FeedStockService.apply_movement(movement)
        movements.append(movement)
        remaining -= take

    if remaining > 0:
        raise ValidationError(
            gettext('Недостаточно корма {name} на складе {name2}: не хватило {remaining}.').format(name=request.feed_item.name, name2=request.warehouse.name, remaining=remaining)
        )

    return movements


# ---------------------------------------------------------------------------
# Прогноз "хватит на N дней" + ежедневный расход.
# ---------------------------------------------------------------------------

def total_stock(*, tenant, feed_item: FeedItem | None = None) -> Decimal:
    """Совокупный остаток по item (или по всем item) в tenant'е."""
    qs = FeedStockBalance.objects.filter(tenant=tenant)
    if feed_item:
        qs = qs.filter(batch__feed_item=feed_item)
    agg = qs.aggregate(total=Sum("quantity"))
    return Decimal(agg["total"] or 0)


def average_daily_consumption(*, tenant, feed_item: FeedItem,
                              window_days: int = 30) -> Decimal:
    """
    Средний дневной расход item за N дней (по issue-движениям).
    Если за окно нет данных — 0.
    """
    since = timezone.localdate() - timedelta(days=window_days)
    qs = FeedStockMovement.objects.filter(
        tenant=tenant,
        batch__feed_item=feed_item,
        movement_type=FeedStockMovement.MovementType.ISSUE,
        movement_date__gte=since,
    )
    total = qs.aggregate(s=Sum("quantity"))["s"] or Decimal("0")
    if total <= 0:
        return Decimal("0")
    return (Decimal(total) / Decimal(window_days)).quantize(Decimal("0.001"))


def days_remaining(*, tenant, feed_item: FeedItem,
                   window_days: int = 30) -> int | None:
    """
    На сколько дней хватит корма текущего остатка при текущем расходе.
    Если расхода не было — None (нечего экстраполировать).
    """
    daily = average_daily_consumption(tenant=tenant, feed_item=feed_item,
                                      window_days=window_days)
    if daily <= 0:
        return None
    stock = total_stock(tenant=tenant, feed_item=feed_item)
    if stock <= 0:
        return 0
    return int(stock / daily)


def feed_horizon_summary(*, tenant, window_days: int = 30) -> list[dict]:
    """
    Сводка по всем активным кормам tenant'а: остаток + дневной расход + дней в запасе.
    Используется в дашборде владельца ("кормовой горизонт") и виджете
    "корма заканчиваются".

    Считается двумя группирующими запросами (остатки и issue-расход за окно),
    а не парой запросов на каждый корм: на ферме с 100+ позициями старый
    вариант давал 200+ SELECT'ов на каждую загрузку дашборда.
    Математика 1:1 с total_stock()/average_daily_consumption().
    """
    items = list(
        FeedItem.objects.filter(tenant=tenant, is_active=True).order_by("name")
    )

    stock_by_item = {
        row["batch__feed_item_id"]: row["total"] or Decimal("0")
        for row in (
            FeedStockBalance.objects.filter(tenant=tenant)
            .values("batch__feed_item_id")
            .annotate(total=Sum("quantity"))
        )
    }

    since = timezone.localdate() - timedelta(days=window_days)
    issued_by_item = {
        row["batch__feed_item_id"]: row["total"] or Decimal("0")
        for row in (
            FeedStockMovement.objects.filter(
                tenant=tenant,
                movement_type=FeedStockMovement.MovementType.ISSUE,
                movement_date__gte=since,
            )
            .values("batch__feed_item_id")
            .annotate(total=Sum("quantity"))
        )
    }

    summary = []
    for item in items:
        stock = Decimal(stock_by_item.get(item.id) or 0)
        issued = Decimal(issued_by_item.get(item.id) or 0)
        daily = (
            (issued / Decimal(window_days)).quantize(Decimal("0.001"))
            if issued > 0 else Decimal("0")
        )
        days = None
        if daily > 0:
            days = int(stock / daily) if stock > 0 else 0
        summary.append({
            "feed_item_id": str(item.id),
            "name": item.name,
            "feed_type": item.feed_type,
            "unit": item.unit,
            "stock": stock,
            "daily": daily,
            "days_remaining": days,
        })
    return summary
