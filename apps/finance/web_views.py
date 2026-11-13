"""Web UI: дашборд финансов, затраты/выручка, партии, расчёт себестоимости."""
from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext

from apps.accounts.decorators import permission_required
from apps.accounts.services import log_action
from apps.cis.locale_helpers import get_country_settings
from apps.core.models import Animal, HousingGroup
from apps.finance.models import (
    CostCategory,
    CostCenter,
    CostEntry,
    ProductionBatch,
    RevenueEntry,
)
from apps.finance.services import (
    CostCalculatorService,
    FinancialDashboardService,
    _create_cost_entry,
    _get_overhead_center,
    ensure_defaults,
    record_correction,
    record_revenue,
)


def _resolve_period(request) -> tuple[date, date]:
    today = timezone.localdate()
    period_from_raw = request.GET.get("from", today.replace(day=1).isoformat())
    period_to_raw = request.GET.get("to", today.isoformat())
    try:
        period_from = date.fromisoformat(period_from_raw)
        period_to = date.fromisoformat(period_to_raw)
    except ValueError:
        period_from = today.replace(day=1)
        period_to = today
    return period_from, period_to


@permission_required("finance:read")
def finance_dashboard(request):
    tenant = request.user.tenant
    if not tenant:
        return render(request, "finance/dashboard.html", {"tenant": None})

    ensure_defaults(tenant)
    period_from, period_to = _resolve_period(request)
    summary = FinancialDashboardService.summary(
        tenant, period_from=period_from, period_to=period_to,
    )
    settings_loc = get_country_settings(tenant)

    recent_costs = (
        CostEntry.objects.filter(tenant=tenant, is_effective=True)
        .select_related("category")
        .order_by("-event_date", "-created_at")[:5]
    )
    recent_revenue = (
        RevenueEntry.objects.filter(tenant=tenant, is_effective=True)
        .order_by("-event_date", "-created_at")[:5]
    )
    active_batches = ProductionBatch.objects.filter(tenant=tenant, status="active").count()

    return render(request, "finance/dashboard.html", {
        "tenant": tenant,
        "summary": summary,
        "period_from": period_from,
        "period_to": period_to,
        "loc": settings_loc,
        # Совместимые имена для шаблона
        "total_cost_30": summary["total_cost"],
        "total_revenue_30": summary["total_revenue"],
        "margin_30": summary["margin"],
        "active_batches": active_batches,
        "recent_costs": recent_costs,
        "recent_revenue": recent_revenue,
    })


@permission_required("finance:read")
def cost_entry_list(request):
    tenant = request.user.tenant
    period_from, period_to = _resolve_period(request)
    qs = []
    if tenant:
        qs = (
            CostEntry.objects.filter(
                tenant=tenant,
                event_date__gte=period_from,
                event_date__lte=period_to,
            )
            .select_related("category", "cost_center", "target_animal",
                            "target_group", "production_batch")
            .order_by("-event_date", "-created_at")[:500]
        )
    if request.GET.get("format") == "csv":
        from apps.core.export_helpers import csv_response

        return csv_response(
            filename="cost_entries.csv",
            headers=[gettext("Дата"), gettext("Категория"), gettext("Центр затрат"), gettext("Партия"), gettext("Цель"),
                     gettext("Сумма"), gettext("Валюта"), gettext("Источник"), gettext("Документ"), gettext("Описание")],
            rows=([
                e.event_date,
                e.category.name if e.category else "",
                e.cost_center.name if e.cost_center else "",
                e.production_batch.code if e.production_batch else "",
                (e.target_animal.inventory_number if e.target_animal
                 else (e.target_group.name if e.target_group else "")),
                e.amount, e.currency,
                e.get_source_display(),
                e.document_no or "",
                e.description or "",
            ] for e in qs),
        )
    return render(request, "finance/cost_entry_list.html", {
        "entries": qs,
        "period_from": period_from,
        "period_to": period_to,
        "loc": get_country_settings(tenant),
    })


@permission_required("finance:write")
def cost_entry_create(request):
    tenant = request.user.tenant
    if not tenant:
        messages.error(request, gettext("Нет хозяйства."))
        return redirect("finance_dashboard")
    ensure_defaults(tenant)
    if request.method == "POST":
        try:
            category = get_object_or_404(
                CostCategory, pk=request.POST.get("category"), tenant=tenant,
            )
            cost_center_id = request.POST.get("cost_center") or None
            cost_center = None
            if cost_center_id:
                cost_center = get_object_or_404(
                    CostCenter, pk=cost_center_id, tenant=tenant,
                )
            else:
                cost_center = _get_overhead_center(tenant)
            event_date = date.fromisoformat(
                request.POST.get("event_date") or timezone.localdate().isoformat()
            )
            amount = Decimal(request.POST.get("amount", "0") or "0")
            currency = request.POST.get("currency") or tenant.default_currency or "RUB"
            target_animal_id = request.POST.get("target_animal") or None
            target_group_id = request.POST.get("target_group") or None
            production_batch_id = request.POST.get("production_batch") or None
            target_animal = (
                get_object_or_404(Animal, pk=target_animal_id, tenant=tenant)
                if target_animal_id else None
            )
            target_group = (
                get_object_or_404(HousingGroup, pk=target_group_id, tenant=tenant)
                if target_group_id else None
            )
            production_batch = (
                get_object_or_404(ProductionBatch, pk=production_batch_id, tenant=tenant)
                if production_batch_id else None
            )

            entry = _create_cost_entry(
                tenant=tenant,
                category=category,
                cost_center=cost_center,
                amount=amount, currency=currency,
                event_date=event_date,
                target_animal=target_animal,
                target_group=target_group,
                production_batch=production_batch,
                description=request.POST.get("description", "")[:500],
                user=request.user,
                source=CostEntry.Source.MANUAL,
            )
            log_action(
                user=request.user, action="cost_entry_created",
                object_type="CostEntry", object_id=entry.id,
                ip_address=request.META.get("REMOTE_ADDR"),
                metadata={"amount": str(amount), "currency": currency,
                          "category": category.code},
            )
            messages.success(request, gettext('Затрата {amount} {currency} зафиксирована.').format(amount=amount, currency=currency))
            return redirect("cost_entry_list")
        except (ValidationError, ValueError, InvalidOperation) as exc:
            messages.error(request, gettext('Ошибка: {exc}').format(exc=exc))
    return render(request, "finance/cost_entry_form.html", {
        "categories": CostCategory.objects.filter(tenant=tenant, is_active=True),
        "cost_centers": CostCenter.objects.filter(tenant=tenant, is_active=True),
        "animals": Animal.objects.filter(tenant=tenant, status="active")[:200],
        "groups": HousingGroup.objects.filter(tenant=tenant)[:200],
        "batches": ProductionBatch.objects.filter(tenant=tenant)[:100],
        "today": timezone.localdate().isoformat(),
        "default_currency": tenant.default_currency or "RUB",
    })


@permission_required("finance:read")
def revenue_entry_list(request):
    tenant = request.user.tenant
    period_from, period_to = _resolve_period(request)
    qs = []
    if tenant:
        qs = (
            RevenueEntry.objects.filter(
                tenant=tenant,
                event_date__gte=period_from,
                event_date__lte=period_to,
            )
            .select_related("target_animal", "target_group", "production_batch")
            .order_by("-event_date", "-created_at")[:500]
        )
    if request.GET.get("format") == "csv":
        from apps.core.export_helpers import csv_response

        return csv_response(
            filename="revenue_entries.csv",
            headers=[gettext("Дата"), gettext("Источник"), gettext("Партия"), gettext("Цель"),
                     gettext("Количество"), gettext("Ед."), gettext("Сумма"), gettext("Валюта"), gettext("Документ"), gettext("Описание")],
            rows=([
                e.event_date,
                e.get_source_display(),
                e.production_batch.code if e.production_batch else "",
                (e.target_animal.inventory_number if e.target_animal
                 else (e.target_group.name if e.target_group else "")),
                e.quantity or "", e.unit or "",
                e.amount, e.currency,
                e.document_no or "",
                e.description or "",
            ] for e in qs),
        )
    return render(request, "finance/revenue_list.html", {
        "entries": qs,
        "period_from": period_from,
        "period_to": period_to,
        "loc": get_country_settings(tenant),
    })


@permission_required("finance:write")
def revenue_entry_create(request):
    tenant = request.user.tenant
    if not tenant:
        messages.error(request, gettext("Нет хозяйства."))
        return redirect("finance_dashboard")
    if request.method == "POST":
        try:
            event_date = date.fromisoformat(
                request.POST.get("event_date") or timezone.localdate().isoformat()
            )
            amount = Decimal(request.POST.get("amount", "0") or "0")
            source = request.POST.get("source") or RevenueEntry.Source.OTHER
            currency = request.POST.get("currency") or tenant.default_currency or "RUB"
            entry = record_revenue(
                tenant=tenant,
                source=source,
                amount=amount,
                currency=currency,
                event_date=event_date,
                quantity=(Decimal(request.POST.get("quantity")) if request.POST.get("quantity") else None),
                unit=request.POST.get("unit", "")[:10],
                description=request.POST.get("description", "")[:500],
                document_no=request.POST.get("document_no", "")[:80],
                user=request.user,
            )
            log_action(
                user=request.user, action="revenue_entry_created",
                object_type="RevenueEntry", object_id=entry.id,
                ip_address=request.META.get("REMOTE_ADDR"),
                metadata={"source": source, "amount": str(amount), "currency": currency},
            )
            messages.success(request, gettext('Выручка {amount} {currency} зафиксирована.').format(amount=amount, currency=currency))
            return redirect("revenue_entry_list")
        except (ValidationError, ValueError, InvalidOperation) as exc:
            messages.error(request, gettext('Ошибка: {exc}').format(exc=exc))
    return render(request, "finance/revenue_form.html", {
        "sources": RevenueEntry.Source.choices,
        "today": timezone.localdate().isoformat(),
        "default_currency": tenant.default_currency or "RUB",
    })


@permission_required("finance:write")
def cost_correction(request, pk):
    tenant = request.user.tenant
    entry = get_object_or_404(CostEntry, pk=pk, tenant=tenant, is_effective=True)
    if request.method != "POST":
        return redirect("cost_entry_list")
    try:
        new_amount = Decimal(request.POST.get("new_amount", "0") or "0")
        reason = request.POST.get("reason", "")[:200] or "ручная корректировка"
        correction = record_correction(
            original=entry,
            new_amount=new_amount,
            reason=reason,
            user=request.user,
        )
        log_action(
            user=request.user, action="cost_entry_corrected",
            object_type="CostEntry", object_id=correction.id,
            ip_address=request.META.get("REMOTE_ADDR"),
            metadata={"original_id": str(entry.id), "new_amount": str(new_amount), "reason": reason},
        )
        messages.success(request, gettext("Корректирующая запись создана."))
    except (ValidationError, ValueError, InvalidOperation) as exc:
        messages.error(request, gettext('Ошибка: {exc}').format(exc=exc))
    return redirect("cost_entry_list")


@permission_required("finance:read")
def batch_list(request):
    tenant = request.user.tenant
    batches = []
    if tenant:
        batches = (
            ProductionBatch.objects.filter(tenant=tenant)
            .select_related("cost_center")
            .annotate(animal_count=Count("animals"))
            .order_by("-start_date")
        )
    return render(request, "finance/batch_list.html", {"batches": batches})


@permission_required("finance:write")
def batch_create(request):
    tenant = request.user.tenant
    if not tenant:
        messages.error(request, gettext("Нет хозяйства."))
        return redirect("finance_dashboard")
    if request.method == "POST":
        try:
            code = request.POST.get("code", "").strip()
            name = request.POST.get("name", "").strip()
            if not code or not name:
                raise ValidationError(gettext("Код и название обязательны."))
            batch_type = request.POST.get("batch_type", ProductionBatch.BatchType.OTHER)
            start_date = date.fromisoformat(
                request.POST.get("start_date") or timezone.localdate().isoformat()
            )
            end_raw = request.POST.get("end_date") or ""
            end_date = date.fromisoformat(end_raw) if end_raw else None
            ProductionBatch.objects.create(
                code=code, name=name,
                batch_type=batch_type,
                start_date=start_date,
                end_date=end_date,
                tenant=tenant,
            )
            messages.success(request, gettext('Партия «{name}» создана.').format(name=name))
            return redirect("batch_list")
        except (ValidationError, ValueError) as exc:
            messages.error(request, gettext('Ошибка: {exc}').format(exc=exc))
    return render(request, "finance/batch_form.html", {
        "batch_types": ProductionBatch.BatchType.choices,
        "today": timezone.localdate().isoformat(),
    })


@permission_required("finance:read")
def batch_detail(request, pk):
    tenant = request.user.tenant
    batch = get_object_or_404(ProductionBatch, pk=pk, tenant=tenant)
    animals = batch.animals.select_related("animal__species", "animal__breed")
    total_cost = CostCalculatorService.for_batch(batch)
    return render(request, "finance/batch_detail.html", {
        "batch": batch,
        "animals": animals,
        "total_cost": total_cost,
        "loc": get_country_settings(tenant),
    })


@permission_required("finance:read")
def cost_calculator(request):
    """Калькулятор: себестоимость по животному / группе / партии."""
    tenant = request.user.tenant
    period_from, period_to = _resolve_period(request)
    target_type = request.GET.get("type", "group")
    target_id = request.GET.get("id")

    result = None
    target = None

    if tenant and target_id:
        if target_type == "animal":
            target = Animal.objects.filter(pk=target_id, tenant=tenant).first()
            if target:
                result = {
                    "kind": "animal",
                    "target": target,
                    "total": CostCalculatorService.for_animal(
                        target, period_from=period_from, period_to=period_to,
                    ),
                }
        elif target_type == "group":
            target = HousingGroup.objects.filter(pk=target_id, tenant=tenant).first()
            if target:
                result = {
                    "kind": "group",
                    "target": target,
                    "total": CostCalculatorService.for_group(
                        target, period_from=period_from, period_to=period_to,
                    ),
                    "per_head": CostCalculatorService.per_head_for_group(
                        target, period_from=period_from, period_to=period_to,
                    ),
                    "per_kg_gain": CostCalculatorService.per_kg_gain_for_group(
                        target, period_from=period_from, period_to=period_to,
                    ),
                }
        elif target_type == "batch":
            target = ProductionBatch.objects.filter(pk=target_id, tenant=tenant).first()
            if target:
                result = {
                    "kind": "batch",
                    "target": target,
                    "total": CostCalculatorService.for_batch(target),
                }

    return render(request, "finance/cost_calc.html", {
        "result": result,
        "target_type": target_type,
        "period_from": period_from,
        "period_to": period_to,
        "animals": Animal.objects.filter(tenant=tenant)[:300] if tenant else [],
        "groups": HousingGroup.objects.filter(tenant=tenant) if tenant else [],
        "batches": ProductionBatch.objects.filter(tenant=tenant) if tenant else [],
        "loc": get_country_settings(tenant),
    })
