"""Web UI: список рационов, создание, назначение группе, выдача, отчёт план/факт."""
from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext

from apps.accounts.decorators import permission_required
from apps.accounts.services import log_action
from apps.core.models import HousingGroup, Species
from apps.feed.models import FeedItem, FeedWarehouse
from apps.rations.models import Ration, RationAssignment, RationLine
from apps.rations.services import FeedingRequest, aggregate_actual_vs_plan, feed_group


@permission_required("ration:read")
def ration_list(request):
    tenant = request.user.tenant
    rations = (
        Ration.objects.filter(tenant=tenant)
        .select_related("target_species")
        .prefetch_related("lines__feed_item")
        .order_by("name")
    ) if tenant else []
    return render(request, "rations/list.html", {"rations": rations})


@permission_required("ration:write")
def ration_create(request):
    tenant = request.user.tenant
    if not tenant:
        messages.error(request, gettext("Нет хозяйства."))
        return redirect("ration_list")
    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        if not name:
            messages.error(request, gettext("Название обязательно."))
            return redirect("ration_create")
        species_id = request.POST.get("target_species") or None
        target_status = request.POST.get("target_status", Ration.TargetStatus.MAINTENANCE)
        Ration.objects.create(
            name=name,
            target_species_id=species_id,
            target_status=target_status,
            description=request.POST.get("description", "")[:500],
            tenant=tenant,
        )
        messages.success(request, gettext('Рацион «{name}» создан.').format(name=name))
        return redirect("ration_list")
    return render(request, "rations/form.html", {
        "species_list": Species.objects.all(),
        "statuses": Ration.TargetStatus.choices,
    })


@permission_required("ration:read")
def ration_detail(request, pk):
    tenant = request.user.tenant
    ration = get_object_or_404(Ration, pk=pk, tenant=tenant)
    lines = ration.lines.select_related("feed_item").all()
    assignments = ration.assignments.select_related("housing_group").order_by("-start_date")
    return render(request, "rations/detail.html", {
        "ration": ration,
        "lines": lines,
        "assignments": assignments,
        "feed_items": FeedItem.objects.filter(tenant=tenant, is_active=True),
    })


@permission_required("ration:write")
def ration_line_add(request, pk):
    tenant = request.user.tenant
    ration = get_object_or_404(Ration, pk=pk, tenant=tenant)
    if request.method != "POST":
        return redirect("ration_detail", pk=pk)
    feed_item_id = request.POST.get("feed_item")
    quantity_raw = request.POST.get("quantity_per_head_per_day", "0")
    feed_item = get_object_or_404(FeedItem, pk=feed_item_id, tenant=tenant)
    try:
        qty = Decimal(quantity_raw)
        if qty < 0:
            raise InvalidOperation
    except (InvalidOperation, ValueError):
        messages.error(request, gettext("Некорректное количество."))
        return redirect("ration_detail", pk=pk)

    RationLine.objects.update_or_create(
        ration=ration, feed_item=feed_item,
        defaults={
            "quantity_per_head_per_day": qty,
            "unit": request.POST.get("unit", feed_item.unit),
            "tenant": tenant,
            "note": request.POST.get("note", "")[:200],
        },
    )
    messages.success(request, gettext("Строка рациона сохранена."))
    return redirect("ration_detail", pk=pk)


@permission_required("ration:write")
def ration_assign(request):
    tenant = request.user.tenant
    if not tenant:
        messages.error(request, gettext("Нет хозяйства."))
        return redirect("ration_list")
    if request.method == "POST":
        try:
            ration = get_object_or_404(Ration, pk=request.POST.get("ration"), tenant=tenant)
            group = get_object_or_404(HousingGroup, pk=request.POST.get("housing_group"), tenant=tenant)
            start = date.fromisoformat(request.POST.get("start_date") or timezone.localdate().isoformat())
            end_raw = request.POST.get("end_date") or ""
            end = date.fromisoformat(end_raw) if end_raw else None
            head_override = request.POST.get("head_count_override") or None
            assign = RationAssignment(
                ration=ration,
                housing_group=group,
                start_date=start,
                end_date=end,
                head_count_override=int(head_override) if head_override else None,
                assigned_by=request.user,
                tenant=tenant,
                note=request.POST.get("note", "")[:300],
            )
            assign.full_clean()
            assign.save()
            log_action(
                user=request.user, action="ration_assigned",
                object_type="RationAssignment", object_id=assign.id,
                ip_address=request.META.get("REMOTE_ADDR"),
            )
            messages.success(request, gettext('Рацион «{name}» назначен группе «{name2}».').format(name=ration.name, name2=group.name))
            return redirect("ration_assign_list")
        except (ValidationError, ValueError) as exc:
            messages.error(request, gettext('Ошибка: {exc}').format(exc=exc))
    return render(request, "rations/assign_form.html", {
        "rations": Ration.objects.filter(tenant=tenant, is_active=True),
        "groups": HousingGroup.objects.filter(tenant=tenant),
        "today": timezone.localdate().isoformat(),
    })


@permission_required("ration:read")
def ration_assign_list(request):
    tenant = request.user.tenant
    assignments = (
        RationAssignment.objects.filter(tenant=tenant)
        .select_related("ration", "housing_group")
        .order_by("-start_date")[:200]
    ) if tenant else []
    return render(request, "rations/assign_list.html", {"assignments": assignments})


@permission_required("ration:write")
def feeding_create(request, assignment_pk):
    tenant = request.user.tenant
    assignment = get_object_or_404(
        RationAssignment.objects.select_related("ration", "housing_group"),
        pk=assignment_pk, tenant=tenant,
    )
    if request.method == "POST":
        try:
            warehouse = get_object_or_404(
                FeedWarehouse,
                pk=request.POST.get("warehouse"), tenant=tenant,
            )
            fed_at_raw = request.POST.get("fed_at") or timezone.localdate().isoformat()
            fed_at = date.fromisoformat(fed_at_raw)
            head_override = request.POST.get("head_count") or None
            days = int(request.POST.get("days", "1") or "1")
            req = FeedingRequest(
                assignment=assignment,
                warehouse=warehouse,
                fed_at=fed_at,
                head_count=int(head_override) if head_override else None,
                days=days,
                user=request.user,
                note=request.POST.get("note", "")[:300],
            )
            feeding = feed_group(req)
            log_action(
                user=request.user, action="feeding_recorded",
                object_type="FeedingRecord", object_id=feeding.id,
                ip_address=request.META.get("REMOTE_ADDR"),
                metadata={
                    "head_count": feeding.head_count,
                    "actual_cost": str(feeding.actual_cost),
                    "expected_cost": str(feeding.expected_cost),
                },
            )
            messages.success(
                request,
                gettext('Выдача оформлена. Факт: {actual_cost} {currency}, план: {expected_cost} {currency}.').format(actual_cost=feeding.actual_cost, currency=feeding.currency, expected_cost=feeding.expected_cost),
            )
            return redirect("ration_assign_list")
        except ValidationError as exc:
            messages.error(request, gettext('Ошибка: {exc}').format(exc=exc))
        except Exception as exc:  # noqa: BLE001
            messages.error(request, gettext('Ошибка: {exc}').format(exc=exc))
    return render(request, "rations/feeding_form.html", {
        "assignment": assignment,
        "warehouses": FeedWarehouse.objects.filter(tenant=tenant, is_active=True),
        "today": timezone.localdate().isoformat(),
    })


@permission_required("ration:read")
def feeding_report(request):
    tenant = request.user.tenant
    today = timezone.localdate()
    period_from_raw = request.GET.get("from", today.replace(day=1).isoformat())
    period_to_raw = request.GET.get("to", today.isoformat())
    try:
        period_from = date.fromisoformat(period_from_raw)
        period_to = date.fromisoformat(period_to_raw)
    except ValueError:
        period_from = today.replace(day=1)
        period_to = today

    summary = {}
    by_group = []
    if tenant:
        summary = aggregate_actual_vs_plan(
            tenant=tenant, period_from=period_from, period_to=period_to,
        )
        for grp in HousingGroup.objects.filter(tenant=tenant).select_related("species"):
            data = aggregate_actual_vs_plan(
                tenant=tenant, group=grp, period_from=period_from, period_to=period_to,
            )
            if data["feedings_count"] > 0:
                by_group.append({"group": grp, **data})
    return render(request, "rations/feeding_report.html", {
        "summary": summary,
        "by_group": by_group,
        "period_from": period_from,
        "period_to": period_to,
    })
