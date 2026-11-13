"""Web views для интеграции — страница конфликтов синхронизации."""

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext

from apps.accounts.decorators import permission_required

from .models import SyncConflictLog


@permission_required("sync:read")
def conflict_list(request):
    tenant = request.user.tenant
    if not tenant:
        return render(request, "integration/conflict_list.html", {"conflicts": []})

    conflicts = SyncConflictLog.objects.filter(tenant=tenant).select_related("resolved_by")

    # Filter by status
    status = request.GET.get("status", "pending")
    if status == "pending":
        conflicts = conflicts.filter(resolved_at__isnull=True)
    elif status == "resolved":
        conflicts = conflicts.filter(resolved_at__isnull=False)

    return render(request, "integration/conflict_list.html", {
        "conflicts": conflicts[:50],
        "current_status": status,
    })


@permission_required("sync:write")
def conflict_resolve(request, pk):
    tenant = request.user.tenant
    conflict = get_object_or_404(SyncConflictLog, pk=pk, tenant=tenant)

    if request.method == "POST" and not conflict.resolved_at:
        from .forms import ConflictResolutionForm

        form = ConflictResolutionForm(request.POST)
        if form.is_valid():
            resolution = form.cleaned_data["resolution"]
            conflict.resolution = resolution
            conflict.resolved_by = request.user
            conflict.resolved_at = timezone.now()
            conflict.save(update_fields=["resolution", "resolved_by", "resolved_at"])
            labels = {"local": gettext("локальная версия"), "remote": gettext("удалённая версия"), "manual": gettext("ручное решение")}
            messages.success(request, gettext('Конфликт разрешён: {labels}').format(labels=labels[resolution]))

    return redirect("conflict_list")


# ---------------------------------------------------------------------------
# Обмен с ВетИС: проблемные outbox-события + конфликты сверки
# ---------------------------------------------------------------------------

OUTBOX_FILTERS = {
    "problems": ("dead_letter", "rejected", "expired", "manual", "failed"),
    "queue": ("pending", "submitted", "awaiting_result"),
    "done": ("sent", "cancelled"),
}


@permission_required("sync:read")
def outbox_list(request):
    """Состояние обмена с ВетИС для своего хозяйства."""
    from django.conf import settings
    from django.db.models import Count

    from .models import OutboxEvent, ReconciliationConflict

    tenant = request.user.tenant
    current = request.GET.get("filter", "problems")
    statuses = OUTBOX_FILTERS.get(current, OUTBOX_FILTERS["problems"])
    events = OutboxEvent.objects.none()
    counts = {}
    conflicts = ReconciliationConflict.objects.none()
    if tenant:
        base = OutboxEvent.objects.filter(tenant=tenant)
        events = base.filter(status__in=statuses).order_by("-created_at")[:100]
        counts = dict(base.values_list("status").annotate(n=Count("id")))
        conflicts = ReconciliationConflict.objects.filter(
            tenant=tenant, status=ReconciliationConflict.Status.OPEN,
        ).order_by("-detected_at")[:50]
    return render(request, "integration/outbox_list.html", {
        "events": events,
        "counts": counts,
        "current_filter": current,
        "reconciliation_conflicts": conflicts,
        "herriot_enabled": getattr(settings, "HERRIOT_ENABLED", False),
        "vetis_env": getattr(settings, "VETIS_ENV", "mock"),
    })


@permission_required("sync:write")
def outbox_retry_view(request, pk):
    from .models import OutboxEvent
    from .services import OutboxRetryError, retry_outbox_event

    event = get_object_or_404(OutboxEvent, pk=pk, tenant=request.user.tenant)
    if request.method == "POST":
        try:
            outcome = retry_outbox_event(event)
            messages.success(request, gettext('Событие «{event_type}»: {outcome}.').format(event_type=event.event_type, outcome=outcome))
        except OutboxRetryError as exc:
            messages.warning(request, str(exc))
    return redirect("outbox_list")


@permission_required("sync:write")
def outbox_resolve_manual_view(request, pk):
    """Оператор внёс коррекцию/отмену в ВетИС вручную — закрыть событие."""
    from .models import OutboxEvent

    event = get_object_or_404(
        OutboxEvent, pk=pk, tenant=request.user.tenant, status=OutboxEvent.EventStatus.MANUAL,
    )
    if request.method == "POST":
        from .forms import ManualOutboxResolutionForm

        form = ManualOutboxResolutionForm(request.POST)
        if not form.is_valid():
            messages.error(request, gettext("Примечание длиннее 500 символов."))
            return redirect("outbox_list")
        note = form.cleaned_data["note"]
        event.result_payload = {
            **(event.result_payload or {}),
            "resolved_manually_by": str(request.user.pk),
            "resolved_manually_at": timezone.now().isoformat(),
            "note": note,
        }
        event.mark_sent(result=event.result_payload)
        messages.success(request, gettext("Событие отмечено как внесённое в ВетИС вручную."))
    return redirect("outbox_list")


@permission_required("sync:write")
def reconciliation_resolve_view(request, pk):
    from .models import ReconciliationConflict

    conflict = get_object_or_404(
        ReconciliationConflict, pk=pk, tenant=request.user.tenant,
        status=ReconciliationConflict.Status.OPEN,
    )
    if request.method == "POST":
        from .forms import ReconciliationDecisionForm

        form = ReconciliationDecisionForm(request.POST)
        if form.is_valid():
            conflict.status = form.cleaned_data["status"]
            conflict.resolved_by = request.user
            conflict.resolved_at = timezone.now()
            conflict.resolution_note = form.cleaned_data["note"]
            conflict.save(update_fields=["status", "resolved_by", "resolved_at", "resolution_note"])
            messages.success(request, gettext('Конфликт сверки: {get_status_display}.').format(get_status_display=conflict.get_status_display().lower()))
    return redirect("outbox_list")
