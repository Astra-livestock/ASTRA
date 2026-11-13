"""Экспорт CSV, XLSX и СЕЛЭКС."""

import structlog
from django.http import HttpResponse
from django.shortcuts import render
from django.utils.translation import gettext

from apps.accounts.decorators import permission_required

from ..models import Animal, Species

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

@permission_required("report:export")
def export_animals(request):
    return render(request, "core/export.html", {
        "species_list": Species.objects.all(),
    })


@permission_required("report:export")
def export_animals_file(request):
    """Экспорт в CSV или XLSX."""
    tenant = request.user.tenant
    if not tenant:
        return HttpResponse(gettext("Нет хозяйства"), status=400)

    fmt = request.GET.get("format", "xlsx")
    qs = Animal.objects.filter(tenant=tenant).select_related("species", "breed", "current_group")

    species_code = request.GET.get("species")
    if species_code:
        qs = qs.filter(species__code=species_code)
    status_filter = request.GET.get("status")
    if status_filter:
        qs = qs.filter(status=status_filter)

    from ..exports import csv_response, xlsx_response

    if fmt == "csv":
        return csv_response(qs)
    return xlsx_response(qs)


# ---------------------------------------------------------------------------
# СЕЛЭКС — обмен данными с системой племенного учёта (§D.8)
# Формат: CSV, кодировка Windows-1251, разделитель «;»
# ---------------------------------------------------------------------------

@permission_required("report:export")
def export_seleks(request):
    """Экспорт в формат СЕЛЭКС (CSV, Windows-1251, ';')."""
    tenant = request.user.tenant
    if not tenant:
        return HttpResponse(gettext("Нет хозяйства"), status=400)

    qs = Animal.objects.filter(tenant=tenant).select_related(
        "species", "breed", "current_group", "mother", "father",
    )
    species_code = request.GET.get("species")
    if species_code:
        qs = qs.filter(species__code=species_code)

    from ..exports import seleks_response

    return seleks_response(qs)
