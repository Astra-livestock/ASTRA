"""
RussiaAdapter — обёртка над существующим apps.integration слоем.

Не дублируем SOAP/AMS-логику Хорриот: вызовы build_*() возвращают payload
для совместимости с CIS-фабрикой, а реальная отправка остаётся в
apps.integration через signals → Outbox → SoapVetisClient.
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


class RussiaAdapter(StateSystemAdapter):
    country_code = "RU"
    gov_system = "vetis"
    capabilities = AdapterCapability(
        can_register_animal=True,
        can_send_vet_event=True,
        can_send_identifier=True,
        can_register_transfer=True,
        can_register_culling=True,
        realtime_api=True,
        requires_manual_submission=False,
    )

    def build_animal_registry(self, *, tenant, period_from=None, period_to=None) -> ExportPayload:
        from apps.core.models import Animal

        qs = Animal.objects.filter(tenant=tenant)
        if period_from:
            qs = qs.filter(created_at__date__gte=period_from)
        if period_to:
            qs = qs.filter(created_at__date__lte=period_to)

        headers = ["uin", "inventory_number", "species", "breed", "sex", "date_of_birth", "status"]
        rows = []
        for a in qs.select_related("species", "breed"):
            uin = ""
            primary = a.identifiers.filter(identifier_type="uin", is_active=True).first()
            if primary:
                uin = primary.value
            rows.append([
                uin,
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
                "country": "RU",
                "gov_system": "vetis",
                "tenant_id": str(tenant.id),
                "period_from": period_from.isoformat() if period_from else "",
                "period_to": period_to.isoformat() if period_to else "",
                "note": gettext("В РФ предпочтителен прямой Outbox-канал (apps.integration), "
                        "файл-экспорт — резерв для офлайн-сценариев."),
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
        headers = ["event_date", "animal_inv", "action_type", "drug", "dose", "result"]
        rows = [
            [
                a.event_date.isoformat(),
                a.animal.inventory_number,
                a.action_type,
                a.drug.name if a.drug else "",
                a.dose,
                (a.result or "")[:200],
            ]
            for a in qs
        ]
        return ExportPayload(
            headers=headers,
            rows=rows,
            metadata={
                "country": "RU",
                "gov_system": "vetis",
                "tenant_id": str(tenant.id),
                "period_from": period_from.isoformat(),
                "period_to": period_to.isoformat(),
            },
        )

    def submit(self, payload: ExportPayload, *, job) -> SubmitOutcome:
        # В РФ реальная отправка идёт через apps.integration Outbox, а
        # GovExportJob используется только как "резервный/офлайн" путь:
        # помечаем job как готовый к ручной загрузке и оставляем оператору.
        return SubmitOutcome(
            accepted=True,
            reference_id="rus-file-export",
            message=gettext("Файл подготовлен. Для штатной отправки используйте Outbox ВетИС "
                    "(apps.integration) — он работает автоматически."),
        )
