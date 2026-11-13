"""
Web UI для apps.feed: дашборд склада, список движений, форма оформления
прихода, форма выдачи (FIFO), прогноз кормового горизонта.
"""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext

from apps.accounts.decorators import permission_required
from apps.accounts.services import log_action
from apps.feed.models import (
    FeedBatch,
    FeedItem,
    FeedStockMovement,
    FeedSupplier,
    FeedWarehouse,
)
from apps.feed.services import (
    IssueRequest,
    feed_horizon_summary,
    fifo_issue,
    record_purchase,
)


@permission_required("feed:read")
def feed_dashboard(request):
    tenant = request.user.tenant
    if not tenant:
        return render(request, "feed/dashboard.html", {"tenant": None})

    items_count = FeedItem.objects.filter(tenant=tenant, is_active=True).count()
    batches_count = FeedBatch.objects.filter(tenant=tenant).count()
    warehouses_count = FeedWarehouse.objects.filter(tenant=tenant, is_active=True).count()
    movements_30d = FeedStockMovement.objects.filter(
        tenant=tenant, movement_date__gte=timezone.localdate().replace(day=1),
    ).count()

    horizon = feed_horizon_summary(tenant=tenant, window_days=30)
    horizon_critical = [h for h in horizon if h["days_remaining"] is not None and h["days_remaining"] < 7]

    expiring_soon = (
        FeedBatch.objects.filter(
            tenant=tenant,
            expires_at__isnull=False,
            expires_at__lte=timezone.localdate() + timedelta(days=30),
        )
        .select_related("feed_item")
        .order_by("expires_at")[:10]
    )

    return render(request, "feed/dashboard.html", {
        "tenant": tenant,
        "items_count": items_count,
        "batches_count": batches_count,
        "warehouses_count": warehouses_count,
        "movements_30d": movements_30d,
        "horizon": horizon,
        "horizon_critical": horizon_critical,
        "expiring_soon": expiring_soon,
    })


@permission_required("feed:read")
def feed_item_list(request):
    tenant = request.user.tenant
    items = (
        FeedItem.objects.filter(tenant=tenant)
        .order_by("name")
    ) if tenant else []
    return render(request, "feed/item_list.html", {"items": items})


@permission_required("feed:write")
def feed_item_create(request):
    tenant = request.user.tenant
    if not tenant:
        messages.error(request, gettext("Нет хозяйства."))
        return redirect("feed_item_list")

    if request.method == "POST":
        sku = request.POST.get("sku", "").strip()
        name = request.POST.get("name", "").strip()
        feed_type = request.POST.get("feed_type", FeedItem.FeedType.OTHER)
        unit = request.POST.get("unit", FeedItem.Unit.KG)
        if not sku or not name:
            messages.error(request, gettext("SKU и название обязательны."))
            return redirect("feed_item_create")
        try:
            FeedItem.objects.create(
                sku=sku, name=name, feed_type=feed_type, unit=unit, tenant=tenant,
                description=request.POST.get("description", "")[:1000],
            )
            messages.success(request, gettext('Карточка корма «{name}» создана.').format(name=name))
            return redirect("feed_item_list")
        except Exception as exc:  # noqa: BLE001
            messages.error(request, gettext('Ошибка: {exc}').format(exc=exc))
            return redirect("feed_item_create")

    return render(request, "feed/item_form.html", {
        "feed_types": FeedItem.FeedType.choices,
        "units": FeedItem.Unit.choices,
    })


@permission_required("feed:read")
def feed_batch_list(request):
    tenant = request.user.tenant
    batches = (
        FeedBatch.objects.filter(tenant=tenant)
        .select_related("feed_item", "supplier")
        .order_by("-manufactured_at", "-created_at")[:300]
    ) if tenant else []
    return render(request, "feed/batch_list.html", {"batches": batches})


@permission_required("feed:write")
def feed_purchase(request):
    """Форма оформления прихода."""
    tenant = request.user.tenant
    if not tenant:
        messages.error(request, gettext("Нет хозяйства."))
        return redirect("feed_dashboard")

    if request.method == "POST":
        try:
            feed_item = get_object_or_404(FeedItem, pk=request.POST.get("feed_item"), tenant=tenant)
            warehouse = get_object_or_404(FeedWarehouse, pk=request.POST.get("warehouse"), tenant=tenant)
            quantity = Decimal(request.POST.get("quantity", "0"))
            unit_cost = Decimal(request.POST.get("unit_cost", "0") or "0")
            batch_number = request.POST.get("batch_number", "").strip()
            supplier_id = request.POST.get("supplier") or None
            supplier = FeedSupplier.objects.filter(pk=supplier_id, tenant=tenant).first() if supplier_id else None
            mfg = request.POST.get("manufactured_at") or None
            exp = request.POST.get("expires_at") or None
            mfg_date = date.fromisoformat(mfg) if mfg else None
            exp_date = date.fromisoformat(exp) if exp else None

            batch, _ = FeedBatch.objects.get_or_create(
                tenant=tenant,
                feed_item=feed_item,
                batch_number=batch_number,
                defaults={
                    "supplier": supplier,
                    "manufactured_at": mfg_date,
                    "expires_at": exp_date,
                    "initial_quantity": quantity,
                    "unit_cost": unit_cost,
                    "currency": tenant.default_currency or "RUB",
                },
            )
            movement = record_purchase(
                batch=batch,
                warehouse=warehouse,
                quantity=quantity,
                unit=feed_item.unit,
                unit_cost=unit_cost,
                user=request.user,
                document_no=request.POST.get("document_no", "")[:80],
            )
            log_action(
                user=request.user, action="feed_purchase_recorded",
                object_type="FeedStockMovement", object_id=movement.id,
                ip_address=request.META.get("REMOTE_ADDR"),
                metadata={"batch": str(batch.id), "quantity": str(quantity)},
            )
            messages.success(
                request,
                gettext('Приход {quantity} {unit} «{name}» оформлен.').format(quantity=quantity, unit=feed_item.unit, name=feed_item.name),
            )
            return redirect("feed_dashboard")
        except (ValidationError, InvalidOperation) as exc:
            messages.error(request, gettext('Ошибка ввода: {exc}').format(exc=exc))
        except Exception as exc:  # noqa: BLE001
            messages.error(request, gettext('Ошибка: {exc}').format(exc=exc))

    return render(request, "feed/purchase_form.html", {
        "items": FeedItem.objects.filter(tenant=tenant, is_active=True),
        "warehouses": FeedWarehouse.objects.filter(tenant=tenant, is_active=True),
        "suppliers": FeedSupplier.objects.filter(tenant=tenant, is_active=True),
        "today": timezone.localdate().isoformat(),
        "default_currency": tenant.default_currency or "RUB",
    })


@permission_required("feed:write")
def feed_issue(request):
    """Форма выдачи (FIFO)."""
    tenant = request.user.tenant
    if not tenant:
        messages.error(request, gettext("Нет хозяйства."))
        return redirect("feed_dashboard")

    from apps.core.models import HousingGroup

    if request.method == "POST":
        try:
            feed_item = get_object_or_404(FeedItem, pk=request.POST.get("feed_item"), tenant=tenant)
            warehouse = get_object_or_404(FeedWarehouse, pk=request.POST.get("warehouse"), tenant=tenant)
            quantity = Decimal(request.POST.get("quantity", "0"))
            group_id = request.POST.get("group") or None
            note = request.POST.get("note", "")[:300]

            issues = fifo_issue(IssueRequest(
                feed_item=feed_item,
                warehouse=warehouse,
                quantity=quantity,
                movement_date=timezone.localdate(),
                consumed_by_group_id=group_id,
                note=note,
                user=request.user,
                document_no=request.POST.get("document_no", "")[:80],
            ))
            log_action(
                user=request.user, action="feed_issue_recorded",
                object_type="FeedStockMovement", object_id=issues[0].id if issues else None,
                ip_address=request.META.get("REMOTE_ADDR"),
                metadata={"item": str(feed_item.id), "quantity": str(quantity), "movements": len(issues)},
            )
            messages.success(
                request,
                gettext('Выдано {quantity} {unit} «{name}» (использовано партий: {len}).').format(quantity=quantity, unit=feed_item.unit, name=feed_item.name, len=len(issues)),
            )
            return redirect("feed_dashboard")
        except ValidationError as exc:
            messages.error(request, f"{exc}")
        except (InvalidOperation, ValueError):
            messages.error(request, gettext("Некорректное количество."))
        except Exception as exc:  # noqa: BLE001
            messages.error(request, gettext('Ошибка: {exc}').format(exc=exc))

    return render(request, "feed/issue_form.html", {
        "items": FeedItem.objects.filter(tenant=tenant, is_active=True),
        "warehouses": FeedWarehouse.objects.filter(tenant=tenant, is_active=True),
        "groups": HousingGroup.objects.filter(tenant=tenant),
        "today": timezone.localdate().isoformat(),
    })


@permission_required("feed:read")
def feed_horizon(request):
    """Прогноз кормового горизонта."""
    tenant = request.user.tenant
    horizon = []
    if tenant:
        horizon = feed_horizon_summary(tenant=tenant, window_days=30)
    return render(request, "feed/horizon.html", {
        "horizon": horizon,
        "tenant": tenant,
    })


@permission_required("feed:read")
def feed_movement_list(request):
    tenant = request.user.tenant
    movements = (
        FeedStockMovement.objects.filter(tenant=tenant)
        .select_related("batch__feed_item", "warehouse", "destination_warehouse",
                        "consumed_by_group", "recorded_by")
        .order_by("-movement_date", "-created_at")[:500]
    ) if tenant else []

    # CSV-экспорт
    if request.GET.get("format") == "csv":
        from apps.core.export_helpers import csv_response

        return csv_response(
            filename="feed_movements.csv",
            headers=[gettext("Дата"), gettext("Тип"), gettext("Корм"), gettext("Партия"), gettext("Склад"), gettext("Кол-во"), gettext("Ед."),
                     gettext("Цена за ед."), gettext("Сумма"), gettext("Валюта"), gettext("Группа"), gettext("Документ"), gettext("Записал")],
            rows=([
                m.movement_date, m.get_movement_type_display(),
                m.batch.feed_item.name, m.batch.batch_number,
                m.warehouse.name, m.quantity, m.unit,
                m.unit_cost or "", m.total_cost or "", m.currency,
                m.consumed_by_group.name if m.consumed_by_group else "",
                m.document_no or "",
                m.recorded_by.email if m.recorded_by else "",
            ] for m in movements),
        )

    return render(request, "feed/movement_list.html", {"movements": movements})


@permission_required("feed:write")
def feed_warehouse_create(request):
    tenant = request.user.tenant
    if not tenant:
        messages.error(request, gettext("Нет хозяйства."))
        return redirect("feed_dashboard")
    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        if not name:
            messages.error(request, gettext("Название склада обязательно."))
            return redirect("feed_warehouse_create")
        FeedWarehouse.objects.create(name=name, tenant=tenant)
        messages.success(request, gettext('Склад «{name}» создан.').format(name=name))
        return redirect("feed_dashboard")
    return render(request, "feed/warehouse_form.html", {})


@permission_required("feed:write")
def feed_supplier_create(request):
    tenant = request.user.tenant
    if not tenant:
        messages.error(request, gettext("Нет хозяйства."))
        return redirect("feed_dashboard")
    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        if not name:
            messages.error(request, gettext("Название поставщика обязательно."))
            return redirect("feed_supplier_create")
        # rating из формы может быть мусором ('abc') — не падаем 500 (как в feed_supplier_update).
        try:
            rating = int(request.POST.get("rating") or 0)
        except (TypeError, ValueError):
            rating = 0
        rating = max(0, min(rating, 5))  # CHECK-констрейнт рейтинга 0–5 → не падаем 500
        FeedSupplier.objects.create(
            name=name,
            tenant=tenant,
            supplier_type=request.POST.get("supplier_type", FeedSupplier.SupplierType.COMPANY),
            contact_person=request.POST.get("contact_person", "")[:200],
            phone=request.POST.get("phone", "")[:40],
            email=request.POST.get("email", "")[:254],
            address=request.POST.get("address", "")[:400],
            website=request.POST.get("website", "")[:200],
            inn=request.POST.get("inn", "")[:20],
            product_types=request.POST.get("product_types", "")[:300],
            status=request.POST.get("status", FeedSupplier.SupplierStatus.ACTIVE),
            rating=rating,
            note=request.POST.get("note", "")[:2000],
        )
        messages.success(request, gettext('Поставщик «{name}» создан.').format(name=name))
        return redirect("feed_supplier_list")
    return render(request, "feed/supplier_form.html", {
        "supplier_types": FeedSupplier.SupplierType.choices,
        "supplier_statuses": FeedSupplier.SupplierStatus.choices,
        "supplier": None,
    })


@permission_required("feed:read")
def feed_supplier_list(request):
    """Список поставщиков с агрегатами."""
    tenant = request.user.tenant
    if not tenant:
        return render(request, "feed/supplier_list.html", {"suppliers": []})

    suppliers_qs = FeedSupplier.objects.filter(tenant=tenant).order_by("name")
    status_filter = request.GET.get("status")
    if status_filter:
        suppliers_qs = suppliers_qs.filter(status=status_filter)
    q = request.GET.get("q")
    if q:
        suppliers_qs = suppliers_qs.filter(name__icontains=q)

    suppliers = []
    for s in suppliers_qs[:200]:
        suppliers.append({
            "obj": s,
            "deliveries": s.total_deliveries(),
            "amount": s.total_amount(),
            "last_date": s.last_delivery_date(),
        })

    summary = {
        "total": FeedSupplier.objects.filter(tenant=tenant).count(),
        "active": FeedSupplier.objects.filter(
            tenant=tenant, status=FeedSupplier.SupplierStatus.ACTIVE,
        ).count(),
        "blocked": FeedSupplier.objects.filter(
            tenant=tenant, status=FeedSupplier.SupplierStatus.BLOCKED,
        ).count(),
    }

    return render(request, "feed/supplier_list.html", {
        "suppliers": suppliers,
        "summary": summary,
        "statuses": FeedSupplier.SupplierStatus.choices,
        "active_status": status_filter or "",
        "q": q or "",
    })


@permission_required("feed:read")
def feed_supplier_detail(request, pk):
    """Карточка поставщика с историей поставок."""
    tenant = request.user.tenant
    supplier = get_object_or_404(FeedSupplier, pk=pk, tenant=tenant)
    batches = (
        FeedBatch.objects.filter(tenant=tenant, supplier=supplier)
        .select_related("feed_item")
        .order_by("-manufactured_at", "-created_at")[:100]
    )
    # Сводки по поставщику
    movements = FeedStockMovement.objects.filter(
        tenant=tenant, batch__supplier=supplier,
        movement_type=FeedStockMovement.MovementType.PURCHASE,
    ).select_related("batch__feed_item").order_by("-movement_date")[:50]
    return render(request, "feed/supplier_detail.html", {
        "supplier": supplier,
        "batches": batches,
        "movements": movements,
        "deliveries_count": supplier.total_deliveries(),
        "total_amount": supplier.total_amount(),
        "last_date": supplier.last_delivery_date(),
    })


@permission_required("feed:write")
def feed_supplier_update(request, pk):
    tenant = request.user.tenant
    supplier = get_object_or_404(FeedSupplier, pk=pk, tenant=tenant)
    if request.method == "POST":
        supplier.name = request.POST.get("name", supplier.name).strip()[:200]
        supplier.supplier_type = request.POST.get("supplier_type", supplier.supplier_type)
        supplier.contact_person = request.POST.get("contact_person", "")[:200]
        supplier.phone = request.POST.get("phone", "")[:40]
        supplier.email = request.POST.get("email", "")[:254]
        supplier.address = request.POST.get("address", "")[:400]
        supplier.website = request.POST.get("website", "")[:200]
        supplier.inn = request.POST.get("inn", "")[:20]
        supplier.product_types = request.POST.get("product_types", "")[:300]
        supplier.status = request.POST.get("status", supplier.status)
        try:
            supplier.rating = int(request.POST.get("rating") or 0)
        except (TypeError, ValueError):
            supplier.rating = 0
        supplier.rating = max(0, min(supplier.rating, 5))  # CHECK 0–5 → не 500
        supplier.note = request.POST.get("note", "")[:2000]
        supplier.save()
        messages.success(request, gettext("Поставщик обновлён."))
        return redirect("feed_supplier_detail", pk=supplier.pk)
    return render(request, "feed/supplier_form.html", {
        "supplier": supplier,
        "supplier_types": FeedSupplier.SupplierType.choices,
        "supplier_statuses": FeedSupplier.SupplierStatus.choices,
    })


@permission_required("feed:read")
def feed_warehouse_list(request):
    tenant = request.user.tenant
    if not tenant:
        return render(request, "feed/warehouse_list.html", {"warehouses": []})
    warehouses_qs = (
        FeedWarehouse.objects.filter(tenant=tenant)
        .select_related("location")
        .order_by("name")
    )
    from django.db.models import Sum
    warehouses = []
    for w in warehouses_qs:
        # Сумма остатка на складе
        total_qty = (
            w.balances.aggregate(s=Sum("quantity"))["s"]
            if hasattr(w, "balances") else None
        )
        warehouses.append({
            "obj": w,
            "total_qty": total_qty or 0,
            "batches": w.balances.count() if hasattr(w, "balances") else 0,
        })
    return render(request, "feed/warehouse_list.html", {"warehouses": warehouses})
