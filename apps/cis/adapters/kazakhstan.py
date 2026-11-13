"""
KazakhstanAdapter — экспорт в ИСЖ КЗ (Идентификация и прослеживание животных).

Реальное API ИСЖ для on-prem-систем не публикуется как открытый SOAP/REST —
интеграция выполняется через личный кабинет. Поэтому адаптер работает в
file-export режиме: формирует CSV, оператор загружает вручную.

Структура CSV согласована с публичными требованиями ИСЖ
(Минсельхоз РК, Постановление Правительства РК «О ветеринарии»):
УНСМ (11 цифр), вид, пол, дата рождения, владелец/УНК хозяйства.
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


class KazakhstanAdapter(StateSystemAdapter):
    country_code = "KZ"
    gov_system = "isj_kz"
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
            "unsm",            # Уникальный номер средства маркирования (КЗ-аналог УНСМ)
            "inv_number",      # Инвентарный номер фермы
            "species_code",
            "breed",
            "sex",
            "birth_date",
            "owner_iin_bin",   # ИИН/БИН владельца — оператор заполняет при подаче
            "status",
        ]
        rows = []
        for a in qs.select_related("species", "breed"):
            unsm = ""
            primary = a.identifiers.filter(
                identifier_type__in=("ear_tag", "rfid", "microchip"),
                is_active=True,
            ).first()
            if primary:
                unsm = primary.value
            rows.append([
                unsm,
                a.inventory_number,
                a.species.code,
                a.breed.name,
                a.sex,
                a.date_of_birth.isoformat() if a.date_of_birth else "",
                "",  # ИИН/БИН — заполняется оператором при подаче
                a.status,
            ])
        return ExportPayload(
            headers=headers,
            rows=rows,
            metadata={
                "country": "KZ",
                "gov_system": "isj_kz",
                "tenant_id": str(tenant.id),
                "format": "csv",
                "delimiter": ";",
                "encoding": "utf-8-sig",
                "note": gettext("ИИН/БИН владельца не выгружается автоматически (ПДн). "
                        "Оператор подставляет его при загрузке в личный кабинет ИСЖ."),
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
        headers = ["event_date", "unsm", "action_type", "drug_name", "dose", "diagnosis"]
        rows = []
        for v in qs:
            unsm = ""
            primary = v.animal.identifiers.filter(
                identifier_type__in=("ear_tag", "rfid"),
                is_active=True,
            ).first()
            if primary:
                unsm = primary.value
            rows.append([
                v.event_date.isoformat(),
                unsm,
                v.action_type,
                v.drug.name if v.drug else "",
                v.dose,
                (v.diagnosis or "")[:200],
            ])
        return ExportPayload(
            headers=headers,
            rows=rows,
            metadata={
                "country": "KZ",
                "gov_system": "isj_kz",
                "tenant_id": str(tenant.id),
                "period_from": period_from.isoformat(),
                "period_to": period_to.isoformat(),
            },
        )

    def submit(self, payload: ExportPayload, *, job) -> SubmitOutcome:
        # File-export режим — реальная подача делается оператором вручную в
        # личный кабинет ИСЖ. Адаптер помечает job как READY (через
        # сервисный слой), здесь возвращаем "псевдо-принят" для совместимости
        # с GovExportJob.mark_submitted().
        return SubmitOutcome(
            accepted=True,
            reference_id="kz-manual",
            message=gettext("Файл готов. Загрузите его в личный кабинет ИСЖ Минсельхоза РК."),
        )
