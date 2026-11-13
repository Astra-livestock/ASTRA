"""
Сервис рационов: выдача рациона группе → списание корма (FIFO) +
запись CostEntry в apps.finance.

Принцип: выдача создаёт FeedingRecord (план/факт), массив FeedStockMovement
issue (одна на каждую FeedItem рациона) и одну CostEntry на сумму
actual_cost. Источник истины:
- остатки корма        — apps.feed (FeedStockBalance);
- стоимость затрат     — apps.finance (CostEntry);
- учёт выдачи          — apps.rations.FeedingRecord.

CostEntry создаётся не сигналом, а явно из этого сервиса — у нас нет
циклической зависимости feed→rations→finance, и это упрощает retry.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext

from apps.feed.models import FeedWarehouse
from apps.feed.services import IssueRequest, fifo_issue
from apps.rations.models import FeedingRecord, RationAssignment


@dataclass
class FeedingRequest:
    assignment: RationAssignment
    warehouse: FeedWarehouse
    fed_at: date
    head_count: int | None = None
    note: str = ""
    document_no: str = ""
    user: Any = None  # accounts.User или None
    days: int = 1  # сколько суточных норм выдаём за раз (обычно 1)


@transaction.atomic
def feed_group(req: FeedingRequest) -> FeedingRecord:
    """
    Выдать рацион группе: списать корма со склада, создать FeedingRecord
    + соответствующую CostEntry.

    Поведение:
        - читает RationLine для рациона назначения;
        - для каждой строки делает fifo_issue из указанного склада, помечая
          consumed_by_group_id и connecting к рациону через document_no;
        - суммирует total_cost issue-движений → actual_cost;
        - expected_cost = ration.total_cost_per_head_per_day × head × days;
        - вызывает finance.services.record_feed_cost для CostEntry.

    Любая ValidationError (нет остатка, рацион пуст) откатывает всю
    транзакцию.
    """
    if req.assignment is None or not req.assignment.is_active:
        raise ValidationError(gettext("Назначение рациона не активно."))
    if req.days <= 0:
        raise ValidationError(gettext("Количество дней должно быть > 0."))

    head_count = req.head_count if req.head_count is not None else req.assignment.head_count()
    if head_count <= 0:
        raise ValidationError(gettext("В группе нет животных, выдача невозможна."))

    lines = list(req.assignment.ration.lines.select_related("feed_item").all())
    if not lines:
        raise ValidationError(gettext("Рацион пуст: нет строк (RationLine)."))

    movements_total = Decimal("0")
    expected_total = Decimal("0")
    issued_movements = []

    for line in lines:
        qty = (Decimal(line.quantity_per_head_per_day)
               * Decimal(head_count)
               * Decimal(req.days))
        if qty <= 0:
            continue
        movs = fifo_issue(IssueRequest(
            feed_item=line.feed_item,
            warehouse=req.warehouse,
            quantity=qty,
            movement_date=req.fed_at,
            consumed_by_group_id=req.assignment.housing_group_id,
            document_no=req.document_no or f"ration:{req.assignment.id}",
            note=req.note or f"Выдача рациона {req.assignment.ration.name}",
            user=req.user,
        ))
        for m in movs:
            movements_total += Decimal(m.total_cost or 0)
            issued_movements.append(m)
        expected_total += line.daily_cost_per_head() * Decimal(head_count) * Decimal(req.days)

    feeding = FeedingRecord.objects.create(
        ration_assignment=req.assignment,
        housing_group=req.assignment.housing_group,
        fed_at=req.fed_at,
        head_count=head_count,
        expected_cost=expected_total.quantize(Decimal("0.01")),
        actual_cost=movements_total.quantize(Decimal("0.01")),
        currency=req.assignment.tenant.default_currency or "RUB",
        note=req.note,
        recorded_by=req.user,
        tenant=req.assignment.tenant,
    )

    # CostEntry для апликации в finance.
    try:
        from apps.finance.services import record_feed_cost
        record_feed_cost(
            tenant=req.assignment.tenant,
            housing_group=req.assignment.housing_group,
            amount=feeding.actual_cost,
            currency=feeding.currency,
            event_date=req.fed_at,
            description=f"Кормление: {req.assignment.ration.name} ({head_count} гол.)",
            source_type="feeding_record",
            source_id=feeding.id,
            user=req.user,
            idempotency_key=uuid.uuid4(),
        )
    except ImportError:
        # apps.finance ещё не подключено — допустимо в раннем dev'е.
        pass

    return feeding


def aggregate_actual_vs_plan(*, tenant, group=None,
                             period_from: date, period_to: date) -> dict:
    """Суммарный план/факт за период (для отчёта владельца)."""
    qs = FeedingRecord.objects.filter(
        tenant=tenant,
        fed_at__gte=period_from,
        fed_at__lte=period_to,
    )
    if group is not None:
        qs = qs.filter(housing_group=group)
    plan = sum((Decimal(r.expected_cost) for r in qs), Decimal("0"))
    fact = sum((Decimal(r.actual_cost) for r in qs), Decimal("0"))
    return {
        "plan": plan,
        "fact": fact,
        "variance": fact - plan,
        "feedings_count": qs.count(),
    }
