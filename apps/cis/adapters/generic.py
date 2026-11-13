"""
GenericExportAdapter — fallback для стран, для которых нет специализированной
реализации (Узбекистан, Кыргызстан и любая будущая). Универсальный CSV.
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


class GenericExportAdapter(StateSystemAdapter):
    country_code = "??"
    gov_system = "generic"
    capabilities = AdapterCapability(
        can_register_animal=True,
        can_send_vet_event=True,
        can_send_identifier=True,
        can_register_transfer=False,
        can_register_culling=False,
        realtime_api=False,
        requires_manual_submission=True,
    )

    def __init__(self, country_code: str, gov_system: str):
        # Создаём instance per country, не подменяя class-attribute глобально.
        self.country_code = country_code
        self.gov_system = gov_system

    def build_animal_registry(self, *, tenant, period_from=None, period_to=None) -> ExportPayload:
        from apps.core.models import Animal

        qs = Animal.objects.filter(tenant=tenant)
        if period_from:
            qs = qs.filter(created_at__date__gte=period_from)
        if period_to:
            qs = qs.filter(created_at__date__lte=period_to)

        headers = [
            "identifier",
            "inv_number",
            "species",
            "breed",
            "sex",
            "birth_date",
            "status",
        ]
        rows = []
        for a in qs.select_related("species", "breed"):
            ident = ""
            primary = a.identifiers.filter(is_active=True).first()
            if primary:
                ident = primary.value
            rows.append([
                ident,
                a.inventory_number,
                a.species.code,
                a.breed.name,
                a.sex,
                a.date_of_birth.isoformat() if a.date_of_birth else "",
                a.status,
            ])
        return ExportPayload(
            headers=headers,
            rows=rows,
            metadata={
                "country": self.country_code,
                "gov_system": self.gov_system,
                "tenant_id": str(tenant.id),
                "format": "csv",
                "encoding": "utf-8-sig",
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
        headers = ["event_date", "identifier", "action_type", "drug", "dose"]
        rows = []
        for v in qs:
            ident = ""
            primary = v.animal.identifiers.filter(is_active=True).first()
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
                "country": self.country_code,
                "gov_system": self.gov_system,
                "tenant_id": str(tenant.id),
                "period_from": period_from.isoformat(),
                "period_to": period_to.isoformat(),
            },
        )

    def submit(self, payload: ExportPayload, *, job) -> SubmitOutcome:
        return SubmitOutcome(
            accepted=True,
            reference_id=f"{self.country_code.lower()}-manual",
            message=gettext("Файл подготовлен. Реальный API для этой страны не подключён, "
                    "загрузите выгрузку вручную в личный кабинет гос-системы."),
        )
