"""
PDF-экспорт через WeasyPrint (Фаза 2).
Генерирует отчёты из HTML-шаблонов.
"""

import structlog
from django.template.loader import render_to_string
from django.utils.translation import gettext

logger = structlog.get_logger(__name__)


def render_pdf(template_name: str, context: dict) -> bytes:
    """Рендерит HTML-шаблон в PDF через WeasyPrint."""
    try:
        from weasyprint import HTML
    except ImportError:
        logger.error("weasyprint_not_installed", exc_info=True)
        raise ImportError(
            gettext("WeasyPrint не установлен. Установите: pip install weasyprint")
        ) from None

    html_string = render_to_string(template_name, context)
    pdf_bytes = HTML(string=html_string).write_pdf()
    return pdf_bytes


def generate_animal_card_pdf(animal) -> bytes:
    """PDF-карточка животного."""
    from apps.events.models import TransferRecord, WeighingRecord

    weighings = WeighingRecord.objects.filter(
        animal=animal, is_effective=True,
    ).order_by("-event_date")[:10]

    transfers = TransferRecord.objects.filter(
        animal=animal, is_effective=True,
    ).select_related("from_group", "to_group").order_by("-event_date")[:10]

    from apps.veterinary.models import VeterinaryAction
    vet_actions = VeterinaryAction.objects.filter(
        animal=animal, is_effective=True,
    ).select_related("drug").order_by("-event_date")[:10]

    return render_pdf("analytics/pdf/animal_card.html", {
        "animal": animal,
        "weighings": weighings,
        "transfers": transfers,
        "vet_actions": vet_actions,
    })


def generate_herd_report_pdf(tenant, species=None) -> bytes:
    """PDF-отчёт по стаду."""
    from django.db.models import Avg, Count, Q
    from django.utils import timezone

    from apps.core.models import Animal, localize_rows

    qs = Animal.objects.filter(tenant=tenant)
    if species:
        qs = qs.filter(species=species)

    stats = qs.aggregate(
        total=Count("id"),
        active=Count("id", filter=Q(status=Animal.Status.ACTIVE)),
        avg_weight=Avg("last_weight"),
    )

    by_species = localize_rows(
        qs.values("species__name", "species__name_en")
        .annotate(count=Count("id"), avg_weight=Avg("last_weight"))
        .order_by("-count")
    )

    return render_pdf("analytics/pdf/herd_report.html", {
        "tenant": tenant,
        "stats": stats,
        "by_species": by_species,
        "generated_at": timezone.now(),
    })
