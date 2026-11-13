"""Справочник пород."""

import structlog
from django.contrib import messages
from django.db.models import Count, Q
from django.shortcuts import redirect, render
from django.utils.translation import gettext

from apps.accounts.decorators import permission_required

from ..forms import BreedForm
from ..models import Breed, Species

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Breeds
# ---------------------------------------------------------------------------

@permission_required("breed:read")
def breed_list(request):
    # Справочник общий, но счётчик — только по животным своего хозяйства
    # (раньше показывались животные всех хозяйств — P-L8)
    breeds = Breed.objects.select_related("species").annotate(
        animal_count=Count("animals", filter=Q(animals__tenant=request.user.tenant)),
    ).order_by("species__name", "name")

    return render(request, "core/breed_list.html", {"breeds": breeds})


@permission_required("breed:write")
def breed_create(request):
    if request.method == "POST":
        form = BreedForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, gettext('Порода «{name}» добавлена.').format(name=form.instance.name))
            return redirect("breed_list")
    else:
        form = BreedForm()

    return render(request, "core/breed_form.html", {
        "form": form,
        "species_list": Species.objects.all(),
    })
