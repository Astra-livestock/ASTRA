"""
Сервисы ядра: EffectiveStateService + correction/cancellation helpers.

Принцип: единственный источник истины для денормализованных полей Animal —
EffectiveStateService.recalculate_animal(). Last_weight, current_group и
статус «выбыл» меняются только событиями (взвешивание, перемещение,
выбраковка): формы и сериализаторы эти поля не принимают (тесты
test_tenant_isolation: status_culled_only_via_culling_event и др.).
Отмена выбраковки восстанавливает статус, сохранённый в
CullingDecision.previous_status (болен, карантин и т.п.), а не «active».
"""
from django.db import transaction
from django.db.models import Count, Q

from .models import Animal, AnimalGroupHistory


def present_in_group_q(prefix: str = "") -> Q:
    """Условие «животное числится в группе» (Animal.PRESENT_STATUSES), с префиксом связи."""
    return Q(**{f"{prefix}status__in": Animal.PRESENT_STATUSES})


def headcount_annotation() -> Count:
    """Поголовье группы для annotate(): одно правило для всех списков и отчётов."""
    return Count("animals", filter=present_in_group_q("animals__"))


def group_animals(group):
    """Животные, которые по учёту сейчас находятся в группе."""
    return Animal.objects.filter(current_group=group).filter(present_in_group_q())


class EffectiveStateService:
    """
    Вычисляет актуальное состояние животного из event chain.
    Вызывается при: создании события, коррекции, отмене.
    """

    @staticmethod
    @transaction.atomic
    def recalculate_animal(animal):
        from apps.events.models import CullingDecision, TransferRecord, WeighingRecord

        from .models import Animal

        # Блокировка строки животного: два одновременных события по одному
        # животному иначе пересчитывали бы состояние наперегонки, и победил бы
        # тот, кто записал последним, а не самое свежее событие
        caller_instance = animal
        animal = Animal.objects.select_for_update().get(pk=animal.pk)

        # Базовый фильтр: effective + не cancel/correction (только "реальные" события)
        effective_q = {"animal": animal, "is_effective": True, "cancels__isnull": True}

        # last_weight: последний effective WeighingRecord по event_date
        effective_weight = WeighingRecord.objects.filter(
            **effective_q,
        ).order_by("-event_date", "-created_at").first()
        animal.last_weight = effective_weight.weight if effective_weight else None

        # current_group: последний effective TransferRecord по event_date
        effective_transfer = TransferRecord.objects.filter(
            **effective_q,
        ).order_by("-event_date", "-created_at").first()
        if effective_transfer:
            animal.current_group = effective_transfer.to_group
        else:
            # Ни одного действующего перемещения (например, отменено
            # единственное) — возвращаем животное в исходную группу:
            # from_group самого раннего «первичного» перемещения.
            first_transfer = TransferRecord.objects.filter(
                animal=animal,
                cancels__isnull=True,
                correction_of__isnull=True,
            ).order_by("event_date", "created_at").first()
            if first_transfer:
                animal.current_group = first_transfer.from_group

        # status: проверить effective CullingDecision
        effective_culling = CullingDecision.objects.filter(
            **effective_q,
        ).order_by("-event_date", "-created_at").first()
        if effective_culling:
            animal.status = Animal.Status.CULLED
        elif animal.status == Animal.Status.CULLED:
            # отмена выбраковки: вернуть статус, который был до неё
            last_cancelled = CullingDecision.objects.filter(
                animal=animal, cancels__isnull=True, is_effective=False,
            ).order_by("-event_date", "-created_at").first()
            restored = getattr(last_cancelled, "previous_status", "") or Animal.Status.ACTIVE
            animal.status = restored

        animal.save(update_fields=["last_weight", "current_group", "status", "updated_at"])
        for field in ("last_weight", "current_group_id", "status", "updated_at"):
            setattr(caller_instance, field, getattr(animal, field))

    @staticmethod
    def ensure_group_history(transfer):
        """Создать запись AnimalGroupHistory при TransferRecord."""
        if not transfer.is_effective:
            return

        AnimalGroupHistory.objects.create(
            animal=transfer.animal,
            from_group=transfer.from_group,
            to_group=transfer.to_group,
            moved_by=transfer.recorded_by,
            tenant=transfer.tenant,
        )


def after_event_created(event, request=None):
    """
    Единый шаг после записи события учёта — и для REST API, и для web-форм
    (раньше web не писал аудит и иначе заполнял from_group):
    пересчёт состояния животного, история перемещений, журнал аудита.
    """
    from apps.events.models import TransferRecord

    if event.is_effective:
        EffectiveStateService.recalculate_animal(event.animal)
        if isinstance(event, TransferRecord):
            EffectiveStateService.ensure_group_history(event)
    if request is not None:
        from apps.accounts.services import get_client_ip, log_action

        log_action(
            user=request.user,
            action=f"{type(event).__name__.lower()}_created",
            object_type=type(event).__name__,
            object_id=event.id,
            ip_address=get_client_ip(request),
            user_agent=request.META.get("HTTP_USER_AGENT", ""),
        )


# ---------------------------------------------------------------------------
# Correction / cancellation helpers (immutable bypass через queryset.update)
# ---------------------------------------------------------------------------

def _supersede(event, new_event):
    """
    Пометить событие недействующим со ссылкой на заменившее его.
    bulk_update не вызывает BaseEvent.save() (иммутабельность), а
    bulk_update_with_history при этом пишет запись в историю изменений —
    раньше queryset.update() проходил мимо simple_history.
    """
    from simple_history.utils import bulk_update_with_history

    event.is_effective = False
    event.superseded_by = new_event
    bulk_update_with_history([event], type(event), ["is_effective", "superseded_by"])


def mark_corrected(event, correcting_event):
    """Исходное событие заменено коррекцией."""
    _supersede(event, correcting_event)


def mark_cancelled(event, cancelling_event):
    """Исходное событие отменено (superseded_by → событие-отмена)."""
    _supersede(event, cancelling_event)


def find_animal_by_identifier(tenant, value, *, identifier_type=None, include_inactive=False):
    """
    Найти животное хозяйства по метке — ЕДИНОЕ правило для PWA-сканера и
    API /api/animals/by-identifier/ (раньше две реализации с разным
    поведением).

    Порядок: активный идентификатор (основной, затем самый свежий) →
    (по желанию) снятые → устаревшее поле Animal.rfid_tag.
    Возвращает (animal, identifier | None) или (None, None).
    """
    from .models import Animal, AnimalIdentifier

    value = (value or "").strip()
    if not value or tenant is None:
        return None, None
    qs = AnimalIdentifier.objects.filter(tenant=tenant, value=value).select_related(
        "animal__species", "animal__breed", "animal__current_group",
    )
    if identifier_type:
        qs = qs.filter(identifier_type=identifier_type)
    if not include_inactive:
        qs = qs.filter(is_active=True)
    identifier = qs.order_by("-is_active", "-is_primary", "-applied_at").first()
    if identifier is not None:
        return identifier.animal, identifier
    if identifier_type in (None, "", "rfid"):
        animal = (
            Animal.objects.filter(tenant=tenant, rfid_tag=value)
            .select_related("species", "breed", "current_group").first()
        )
        if animal is not None:
            return animal, None
    return None, None


def identifier_summary(identifier, value):
    if identifier is None:
        return {"type": "rfid_legacy", "value": value}
    return {
        "id": str(identifier.id),
        "type": identifier.identifier_type,
        "type_display": identifier.get_identifier_type_display(),
        "value": identifier.value,
        "is_primary": identifier.is_primary,
        "is_active": identifier.is_active,
        "applied_at": identifier.applied_at.isoformat() if identifier.applied_at else None,
    }
