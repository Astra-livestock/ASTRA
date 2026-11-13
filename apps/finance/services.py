"""
Сервисный слой финансов:
    - record_*() helpers для типичных кейсов (корм/вет/смерть/выручка);
    - CostCalculatorService — расчёт себестоимости по животному/группе/партии;
    - DistributorService — распределение косвенных затрат на цели.

Принцип: эти сервисы — единственная точка создания CostEntry/RevenueEntry
из других модулей (apps.feed, apps.veterinary, apps.events). Сигналы
(см. signals.py) делегируют сюда, не дублируя логику.
"""
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils.translation import gettext

from apps.finance.models import (
    CostAllocation,
    CostCategory,
    CostCenter,
    CostEntry,
    ProductionBatch,
    RevenueEntry,
)

# ---------------------------------------------------------------------------
# Дефолтные категории/центры — создаются ленным образом для tenant'а.
# ---------------------------------------------------------------------------

DEFAULT_CATEGORIES = [
    {"code": "FEED", "name": "Корма", "category_type": "feed", "is_indirect": False},
    {"code": "LABOR", "name": "Оплата труда", "category_type": "labor", "is_indirect": True,
     "default_allocation_method": "by_head"},
    {"code": "VET", "name": "Ветеринария", "category_type": "veterinary", "is_indirect": False},
    {"code": "UTIL", "name": "Электричество / коммунальные", "category_type": "utilities",
     "is_indirect": True, "default_allocation_method": "by_head"},
    {"code": "FUEL", "name": "Топливо", "category_type": "fuel", "is_indirect": True,
     "default_allocation_method": "by_head"},
    {"code": "DEPR", "name": "Амортизация", "category_type": "depreciation",
     "is_indirect": True, "default_allocation_method": "by_head"},
    {"code": "DEATH", "name": "Падёж/потери", "category_type": "other", "is_indirect": False},
    {"code": "OTHER", "name": "Прочее", "category_type": "other", "is_indirect": False},
]


def ensure_defaults(tenant) -> None:
    """Создаёт стандартные категории и базовый центр затрат для tenant'а."""
    for c in DEFAULT_CATEGORIES:
        CostCategory.objects.get_or_create(
            tenant=tenant, code=c["code"],
            defaults={**c, "tenant": tenant},
        )
    CostCenter.objects.get_or_create(
        tenant=tenant, code="FARM",
        defaults={
            "name": tenant.name or "Ферма",
            "center_type": CostCenter.CenterType.FARM,
            "tenant": tenant,
        },
    )


def _get_category(tenant, code: str) -> CostCategory:
    cat = CostCategory.objects.filter(tenant=tenant, code=code).first()
    if cat is None:
        ensure_defaults(tenant)
        cat = CostCategory.objects.filter(tenant=tenant, code=code).first()
    if cat is None:
        raise LookupError(gettext('Статья затрат {code!r} не создана для хозяйства.').format(code=code))
    return cat


def _get_overhead_center(tenant) -> CostCenter:
    """Центр затрат уровня фермы (по умолчанию)."""
    cc, _ = CostCenter.objects.get_or_create(
        tenant=tenant, code="FARM",
        defaults={
            "name": tenant.name or "Ферма",
            "center_type": CostCenter.CenterType.FARM,
            "tenant": tenant,
        },
    )
    return cc


# ---------------------------------------------------------------------------
# Public APIs: record_* — единичная фиксация затрат / выручки.
# ---------------------------------------------------------------------------

@transaction.atomic
def record_feed_cost(*, tenant, housing_group=None, animal=None,
                     amount: Decimal, currency: str,
                     event_date: date,
                     description: str = "",
                     source_type: str = "feeding_record",
                     source_id=None,
                     user=None,
                     idempotency_key=None) -> CostEntry | None:
    """Затрата на корма по итогам кормления."""
    if amount is None or amount <= 0:
        return None
    return _create_cost_entry(
        tenant=tenant,
        category=_get_category(tenant, "FEED"),
        cost_center=_get_overhead_center(tenant),
        amount=amount, currency=currency,
        event_date=event_date,
        target_animal=animal, target_group=housing_group,
        description=description,
        source=CostEntry.Source.FEEDING,
        source_type=source_type, source_id=source_id,
        user=user, idempotency_key=idempotency_key,
    )


@transaction.atomic
def record_vet_cost(*, tenant, animal=None, housing_group=None,
                    amount: Decimal, currency: str,
                    event_date: date,
                    description: str = "",
                    source_type: str = "vet_action",
                    source_id=None,
                    user=None,
                    idempotency_key=None) -> CostEntry | None:
    if amount is None or amount <= 0:
        return None
    return _create_cost_entry(
        tenant=tenant,
        category=_get_category(tenant, "VET"),
        cost_center=_get_overhead_center(tenant),
        amount=amount, currency=currency,
        event_date=event_date,
        target_animal=animal, target_group=housing_group,
        description=description,
        source=CostEntry.Source.VET_ACTION,
        source_type=source_type, source_id=source_id,
        user=user, idempotency_key=idempotency_key,
    )


@transaction.atomic
def record_death_loss(*, tenant, animal,
                      amount: Decimal, currency: str,
                      event_date: date,
                      description: str = "",
                      source_type: str = "culling_decision",
                      source_id=None,
                      user=None,
                      idempotency_key=None) -> CostEntry | None:
    """
    Убыток от падежа/выбраковки. Сумма = балансовая стоимость животного
    (передаётся вызывающим: для текущей реализации обычно amount=0,
    оператор может ввести вручную).
    """
    if amount is None or amount <= 0:
        return None
    return _create_cost_entry(
        tenant=tenant,
        category=_get_category(tenant, "DEATH"),
        cost_center=_get_overhead_center(tenant),
        amount=amount, currency=currency,
        event_date=event_date,
        target_animal=animal,
        description=description,
        source=CostEntry.Source.DEATH_LOSS,
        source_type=source_type, source_id=source_id,
        user=user, idempotency_key=idempotency_key,
    )


@transaction.atomic
def record_revenue(*, tenant,
                   source: str,
                   amount: Decimal, currency: str,
                   event_date: date,
                   quantity: Decimal | None = None,
                   unit: str = "",
                   target_animal=None, target_group=None,
                   production_batch=None,
                   description: str = "",
                   document_no: str = "",
                   user=None,
                   idempotency_key=None) -> RevenueEntry:
    """Универсальная запись выручки."""
    if idempotency_key is None:
        idempotency_key = uuid.uuid4()
    existing = RevenueEntry.objects.filter(
        tenant=tenant, idempotency_key=idempotency_key,
    ).first()
    if existing:
        return existing
    return RevenueEntry.objects.create(
        tenant=tenant,
        idempotency_key=idempotency_key,
        event_date=event_date,
        source=source,
        amount=amount,
        currency=currency,
        quantity=quantity,
        unit=unit,
        target_animal=target_animal,
        target_group=target_group,
        production_batch=production_batch,
        description=description,
        document_no=document_no,
        recorded_by=user,
    )


def _create_cost_entry(*, tenant, category, cost_center,
                       amount, currency, event_date,
                       target_animal=None, target_group=None,
                       production_batch=None,
                       description="", source=CostEntry.Source.MANUAL,
                       source_type="", source_id=None,
                       user=None, idempotency_key=None) -> CostEntry:
    if idempotency_key is None:
        idempotency_key = uuid.uuid4()
    existing = CostEntry.objects.filter(
        tenant=tenant, idempotency_key=idempotency_key,
    ).first()
    if existing:
        return existing
    return CostEntry.objects.create(
        tenant=tenant,
        idempotency_key=idempotency_key,
        event_date=event_date,
        category=category,
        cost_center=cost_center,
        production_batch=production_batch,
        target_animal=target_animal,
        target_group=target_group,
        amount=Decimal(amount),
        currency=currency,
        source=source,
        source_type=source_type,
        source_id=source_id,
        description=description,
        recorded_by=user,
    )


@transaction.atomic
def record_correction(*, original: CostEntry, new_amount: Decimal,
                      reason: str, user=None) -> CostEntry:
    """
    Создать корректирующую запись: original помечается is_effective=False,
    создаётся новая CostEntry с признаком corrects=original.
    """
    diff = Decimal(new_amount) - Decimal(original.amount)
    correction = CostEntry.objects.create(
        tenant=original.tenant,
        idempotency_key=uuid.uuid4(),
        event_date=original.event_date,
        category=original.category,
        cost_center=original.cost_center,
        production_batch=original.production_batch,
        target_animal=original.target_animal,
        target_group=original.target_group,
        amount=abs(diff),
        currency=original.currency,
        source=CostEntry.Source.MANUAL,
        source_type=original.source_type,
        source_id=original.source_id,
        description=f"Корректировка [{reason}]: {original.description or ''}",
        corrects=original,
        recorded_by=user,
    )
    CostEntry.objects.filter(pk=original.pk).update(is_effective=False)
    return correction


# ---------------------------------------------------------------------------
# CostCalculator — себестоимость по различным разрезам.
# ---------------------------------------------------------------------------

class CostCalculatorService:
    """
    Источник истины для дашборда / отчётов «себестоимость X за период».

    Семантика:
        - direct cost = CostEntry с прямой привязкой к target_animal/target_group/batch.
        - allocated cost = сумма CostAllocation, направленных на этот target.
        - is_effective=True only.
    """

    @staticmethod
    def for_animal(animal, *, period_from: date, period_to: date) -> Decimal:
        direct = CostEntry.objects.filter(
            tenant=animal.tenant_id,
            target_animal=animal,
            is_effective=True,
            event_date__gte=period_from, event_date__lte=period_to,
        ).aggregate(s=Sum("amount"))["s"] or Decimal("0")
        allocated = CostAllocation.objects.filter(
            tenant=animal.tenant_id,
            target_animal=animal,
            cost_entry__is_effective=True,
            cost_entry__event_date__gte=period_from,
            cost_entry__event_date__lte=period_to,
        ).aggregate(s=Sum("allocated_amount"))["s"] or Decimal("0")
        return Decimal(direct) + Decimal(allocated)

    @staticmethod
    def for_group(group, *, period_from: date, period_to: date) -> Decimal:
        direct = CostEntry.objects.filter(
            tenant=group.tenant_id,
            target_group=group,
            is_effective=True,
            event_date__gte=period_from, event_date__lte=period_to,
        ).aggregate(s=Sum("amount"))["s"] or Decimal("0")
        allocated = CostAllocation.objects.filter(
            tenant=group.tenant_id,
            target_group=group,
            cost_entry__is_effective=True,
            cost_entry__event_date__gte=period_from,
            cost_entry__event_date__lte=period_to,
        ).aggregate(s=Sum("allocated_amount"))["s"] or Decimal("0")
        return Decimal(direct) + Decimal(allocated)

    @staticmethod
    def for_batch(batch: ProductionBatch) -> Decimal:
        direct = CostEntry.objects.filter(
            tenant=batch.tenant_id,
            production_batch=batch,
            is_effective=True,
        ).aggregate(s=Sum("amount"))["s"] or Decimal("0")
        allocated = CostAllocation.objects.filter(
            tenant=batch.tenant_id,
            target_batch=batch,
            cost_entry__is_effective=True,
        ).aggregate(s=Sum("allocated_amount"))["s"] or Decimal("0")
        return Decimal(direct) + Decimal(allocated)

    @staticmethod
    def per_head_for_group(group, *, period_from: date, period_to: date) -> Decimal:
        total = CostCalculatorService.for_group(
            group, period_from=period_from, period_to=period_to,
        )
        head = group.animals.filter(status="active").count()
        if head <= 0:
            return Decimal("0")
        return (total / head).quantize(Decimal("0.01"))

    @staticmethod
    def per_kg_gain_for_group(group, *, period_from: date, period_to: date) -> Decimal | None:
        """
        Себестоимость кг привеса. ADG считается из WeighingRecord:
        первая и последняя массы каждого активного животного в период.
        """
        from apps.events.models import WeighingRecord

        total_cost = CostCalculatorService.for_group(
            group, period_from=period_from, period_to=period_to,
        )
        animals = group.animals.filter(status="active").values_list("id", flat=True)
        if not animals:
            return None

        weighings = WeighingRecord.objects.filter(
            tenant=group.tenant_id,
            animal_id__in=list(animals),
            is_effective=True,
            event_date__gte=period_from, event_date__lte=period_to,
        ).order_by("animal_id", "event_date")
        grouped: dict = {}
        for w in weighings:
            grouped.setdefault(w.animal_id, []).append(w.weight)
        total_gain = Decimal("0")
        for series in grouped.values():
            if len(series) < 2:
                continue
            total_gain += Decimal(series[-1]) - Decimal(series[0])
        if total_gain <= 0:
            return None
        return (Decimal(total_cost) / total_gain).quantize(Decimal("0.01"))


class FinancialDashboardService:
    """Аналитика верхнего уровня для дашборда владельца."""

    @staticmethod
    def summary(tenant, *, period_from: date, period_to: date) -> dict:
        """Сводные расходы / доходы / маржа."""
        cost_qs = CostEntry.objects.filter(
            tenant=tenant, is_effective=True,
            event_date__gte=period_from, event_date__lte=period_to,
        )
        revenue_qs = RevenueEntry.objects.filter(
            tenant=tenant, is_effective=True,
            event_date__gte=period_from, event_date__lte=period_to,
        )
        total_cost = Decimal(cost_qs.aggregate(s=Sum("amount"))["s"] or 0)
        total_revenue = Decimal(revenue_qs.aggregate(s=Sum("amount"))["s"] or 0)

        by_category = list(
            cost_qs.values("category__code", "category__name", "category__category_type")
            .annotate(total=Sum("amount"))
            .order_by("-total")
        )
        by_revenue_source = list(
            revenue_qs.values("source")
            .annotate(total=Sum("amount"))
            .order_by("-total")
        )
        return {
            "period_from": period_from,
            "period_to": period_to,
            "total_cost": total_cost,
            "total_revenue": total_revenue,
            "margin": total_revenue - total_cost,
            "margin_pct": (
                (total_revenue - total_cost) / total_revenue * 100
            ).quantize(Decimal("0.1")) if total_revenue > 0 else Decimal("0"),
            "by_category": by_category,
            "by_revenue_source": by_revenue_source,
        }

    @staticmethod
    def cost_breakdown_by_category(tenant, *, period_from: date, period_to: date) -> list[dict]:
        return list(
            CostEntry.objects.filter(
                tenant=tenant, is_effective=True,
                event_date__gte=period_from, event_date__lte=period_to,
            )
            .values("category__code", "category__name", "category__category_type")
            .annotate(total=Sum("amount"))
            .order_by("-total")
        )


# ---------------------------------------------------------------------------
# DistributorService — равномерное распределение overhead-затраты.
# ---------------------------------------------------------------------------

class DistributorService:
    """Распределение косвенных затрат на цели (животные / группы / партия)."""

    @staticmethod
    @transaction.atomic
    def distribute_equal_by_head(*, cost_entry: CostEntry,
                                 group=None, batch: ProductionBatch | None = None,
                                 animals=None) -> list[CostAllocation]:
        """
        Равномерно распределить cost_entry.amount по головам.
        Источник списка голов:
            - animals      — список Animal (явный);
            - group        — все active животные в группе;
            - batch        — все BatchAnimal в партии;
        """
        targets: list = []
        if animals:
            targets = list(animals)
        elif group is not None:
            targets = list(group.animals.filter(status="active"))
        elif batch is not None:
            targets = [
                ba.animal for ba in batch.animals.select_related("animal").all()
                if ba.left_at is None
            ]
        if not targets:
            return []
        share = (Decimal(cost_entry.amount) / Decimal(len(targets))).quantize(Decimal("0.01"))
        allocations: list[CostAllocation] = []
        for animal in targets:
            allocations.append(CostAllocation.objects.create(
                cost_entry=cost_entry,
                target_animal=animal,
                allocated_amount=share,
                method=CostAllocation.Method.EQUAL,
                tenant=cost_entry.tenant,
            ))
        return allocations
