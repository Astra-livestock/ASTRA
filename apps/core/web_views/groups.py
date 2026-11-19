"""Группы содержания."""

import structlog
from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils.translation import gettext

from apps.accounts.decorators import permission_required

from ..forms import HousingGroupForm
from ..models import HousingGroup, Location, Species
from ..services import headcount_annotation

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Groups
# ---------------------------------------------------------------------------

@permission_required("animal:read")
def group_list(request):
    tenant = request.user.tenant
    groups = (
        HousingGroup.objects.filter(tenant=tenant)
        .select_related("location", "species")
        .annotate(animal_count=headcount_annotation())
    ) if tenant else []

    return render(request, "core/group_list.html", {"groups": groups})


@permission_required("animal:write")
def group_create(request):
    tenant = request.user.tenant
    if request.method == "POST":
        form = HousingGroupForm(request.POST, tenant=tenant)
        if form.is_valid():
            group = form.save(commit=False)
            group.tenant = tenant
            group.save()
            messages.success(request, gettext('Группа «{name}» создана.').format(name=group.name))
            return redirect("group_list")
    else:
        form = HousingGroupForm(tenant=tenant)

    return render(request, "core/group_form.html", {
        "form": form,
        "locations": Location.objects.filter(tenant=tenant) if tenant else [],
        "species_list": Species.objects.all(),
    })
