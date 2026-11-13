"""
BelarusAdapter — экспорт в АИС-Прослеживаемость (Минсельхозпрод РБ).
File-export, как и KZ.
"""
from __future__ import annotations

from datetime import date

from django.utils.translation import gettext

from apps.cis.adapters.base import (
    AdapterCapability,
    ExportPayload,
    StateSystemAdapter,
    SubmitOutcome,
)


class BelarusAdapter(StateSystemAdapter):
    country_code = "BY"
    gov_system = "ais_by"
    capabilities = AdapterCapability(
        can_register_animal=True,
        can_send_vet_event=True,
        can_send_identifier=True,
        can_register_transfer=True,
        can_register_culling=True,
        realtime_api=False,
        requires_manual_submission=True,
    )

    def build_animal_registry(self, *, tenant, period_from=None, period_to=None) -> ExportPayload:
        from apps.core.models import Animal

        qs = Animal.objects.filter(tenant=tenant)
        if period_from:
            qs = qs.filter(created_at__date__gte=period_from)
        if period_to:
            qs = qs.filter(created_at__date__lte=period_to)

        headers = [
            "id_number",   # Идентификационный номер животного БР
            "inv_number",
            "species",
            "breed",
            "sex",
            "birth_date",
            "owner_unp",   # УНП хозяйства — заполняется оператором
            "status",
        ]
        rows = []
        for a in qs.select_related("species", "breed"):
            ident = ""
            primary = a.identifiers.filter(
                identifier_type__in=("ear_tag", "rfid", "microchip"),
                is_active=True,
            ).first()
            if primary:
                ident = primary.value
            rows.append([
                ident,
                a.inventory_number,
                a.species.code,
                a.breed.name,
                a.sex,
                a.date_of_birth.isoformat() if a.date_of_birth else "",
                "",  # УНП — оператор подставляет
                a.status,
            ])
        return ExportPayload(
            headers=headers,
            rows=rows,
            metadata={
                "country": "BY",
                "gov_system": "ais_by",
                "tenant_id": str(tenant.id),
                "format": "csv",
                "delimiter": ";",
                "encoding": "utf-8-sig",
                "note": gettext("УНП хозяйства не выгружается автоматически (ПДн). "
                        "Оператор подставляет его при загрузке в АИС."),
            },
        )

    def build_vet_events(self, *, tenant, period_from: date, period_to: date) -> ExportPayload:
        from apps.veterinary.models import VeterinaryAction

        qs = (
            VeterinaryAction.objects.filter(
                tenant=tenant,
                is_effective=True,
                event_date__gte=period_from,
                event_date__lte=period_to,
            )
            .select_related("animal", "drug")
        )
        headers = ["event_date", "id_number", "action_type", "drug", "dose"]
        rows = []
        for v in qs:
            ident = ""
            primary = v.animal.identifiers.filter(
                identifier_type__in=("ear_tag", "rfid"),
                is_active=True,
            ).first()
            if primary:
                ident = primary.value
            rows.append([
                v.event_date.isoformat(),
                ident,
                v.action_type,
                v.drug.name if v.drug else "",
                v.dose,
            ])
        return ExportPayload(
            headers=headers,
            rows=rows,
            metadata={
                "country": "BY",
                "gov_system": "ais_by",
                "tenant_id": str(tenant.id),
                "period_from": period_from.isoformat(),
                "period_to": period_to.isoformat(),
            },
        )

    def submit(self, payload: ExportPayload, *, job) -> SubmitOutcome:
        return SubmitOutcome(
            accepted=True,
            reference_id="by-manual",
            message=gettext("Файл готов. Загрузите его в АИС-Прослеживаемость Минсельхозпрода РБ."),
        )
