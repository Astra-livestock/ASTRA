"""Перемещения (web)."""

import structlog
from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.translation import gettext

from apps.accounts.decorators import permission_required
from apps.events.models import TransferRecord

from ..models import Animal, HousingGroup
from ..services import after_event_created

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Transfers (web)
# ---------------------------------------------------------------------------

@permission_required("transfer:read")
def transfer_list(request):
    tenant = request.user.tenant
    transfers = (
        TransferRecord.objects.filter(tenant=tenant, is_effective=True)
        .select_related("animal__species", "from_group", "to_group", "recorded_by")
        .order_by("-event_date")[:100]
    ) if tenant else []

    return render(request, "events/transfer_list.html", {"transfers": transfers})


@permission_required("transfer:write")
def transfer_create(request):
    tenant = request.user.tenant

    if request.method == "POST":
        from apps.events.forms import TransferForm
        form = TransferForm(request.POST, tenant=tenant)
        if form.is_valid():
            t = form.save(commit=False)
            t.tenant = tenant
            t.recorded_by = request.user
            if not t.from_group_id:
                t.from_group = t.animal.current_group
            t.save()
            after_event_created(t, request)
            messages.success(request, gettext('Перемещение записано: {animal} → {to_group}').format(animal=t.animal, to_group=t.to_group))
            return redirect("transfer_list")
    else:
        from apps.events.forms import TransferForm
        form = TransferForm(tenant=tenant)

    return render(request, "events/transfer_form.html", {
        "form": form,
        "selected_animal_obj": Animal.objects.filter(tenant=tenant, pk=request.GET.get("animal")).first()
        if tenant and _is_uuid(request.GET.get("animal")) else None,
        "groups": HousingGroup.objects.filter(tenant=tenant) if tenant else [],
        "selected_animal": request.GET.get("animal", ""),
        "today": timezone.localdate().isoformat(),
    })


def _is_uuid(value) -> bool:
    import uuid as _uuid

    try:
        _uuid.UUID(str(value))
        return True
    except (TypeError, ValueError):
        return False
