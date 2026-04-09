"""Web views для аналитики — Chart.js дашборд + PDF-экспорт (Phase 2)."""

from apps.accounts.decorators import role_required
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render

from apps.core.models import Animal, Species


@role_required("admin", "vet", "zootech", "viewer")
def analytics_dashboard(request):
    """Страница аналитики с Chart.js графиками."""
    return render(request, "analytics/dashboard.html")


@role_required("admin", "vet", "zootech", "viewer")
def pdf_animal_card(request, pk):
    """PDF-карточка животного."""
    tenant = request.user.tenant
    animal = get_object_or_404(
        Animal.objects.select_related("species", "breed", "current_group"),
        pk=pk, tenant=tenant,
    )

    try:
        from .pdf_export import generate_animal_card_pdf
        pdf_bytes = generate_animal_card_pdf(animal)
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="animal_{animal.inventory_number}.pdf"'
        return response
    except ImportError:
        return HttpResponse(
            "WeasyPrint не установлен. Установите: pip install weasyprint",
            status=500,
        )


@role_required("admin", "vet", "zootech", "viewer")
def pdf_herd_report(request):
    """PDF-отчёт по стаду."""
    tenant = request.user.tenant
    species_code = request.GET.get("species")
    species = None
    if species_code:
        species = Species.objects.filter(code=species_code).first()

    try:
        from .pdf_export import generate_herd_report_pdf
        pdf_bytes = generate_herd_report_pdf(tenant, species=species)
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        filename = f"herd_report{'_' + species_code if species_code else ''}.pdf"
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response
    except ImportError:
        return HttpResponse(
            "WeasyPrint не установлен. Установите: pip install weasyprint",
            status=500,
        )
