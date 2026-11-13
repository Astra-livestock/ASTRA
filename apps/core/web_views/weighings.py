"""Взвешивания (web)."""

import structlog
from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.translation import gettext

from apps.accounts.decorators import permission_required
from apps.events.models import WeighingRecord

from ..models import Animal
from ..services import after_event_created

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Weighings (web)
# ---------------------------------------------------------------------------

@permission_required("weighing:read")
def weighing_list(request):
    tenant = request.user.tenant
    weighings = (
        WeighingRecord.objects.filter(tenant=tenant, is_effective=True)
        .select_related("animal__species", "recorded_by")
        .order_by("-event_date")[:100]
    ) if tenant else []

    return render(request, "events/weighing_list.html", {"weighings": weighings})


@permission_required("weighing:write")
def weighing_create(request):
    tenant = request.user.tenant

    if request.method == "POST":
        from apps.events.forms import WeighingForm
        form = WeighingForm(request.POST, tenant=tenant)
        if form.is_valid():
            w = form.save(commit=False)
            w.tenant = tenant
            w.recorded_by = request.user
            w.save()
            after_event_created(w, request)
            messages.success(request, gettext('Взвешивание записано: {animal} — {weight} кг').format(animal=w.animal, weight=w.weight))
            return redirect("weighing_list")
    else:
        from apps.events.forms import WeighingForm
        form = WeighingForm(tenant=tenant)

    return render(request, "events/weighing_form.html", {
        "form": form,
        "selected_animal_obj": Animal.objects.filter(tenant=tenant, pk=request.GET.get("animal")).first()
        if tenant and _is_uuid(request.GET.get("animal")) else None,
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
