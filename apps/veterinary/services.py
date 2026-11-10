"""
Жизненный цикл ветеринарного плана (.full-review Q-H7).

planned ──(ветдействие того же типа по животному/группе)──▶ completed
   │
   └──(дата прошла, действия нет; ежедневная задача)──▶ overdue ──▶ completed
"""
from datetime import timedelta

from django.db.models import Q

from .models import VetSchedule

# Действие засчитывается плану, если выполнено не раньше чем за EARLY_DAYS
# до плановой даты (вакцинацию часто делают на пару дней раньше).
EARLY_DAYS = 7


def complete_matching_schedule(action) -> VetSchedule | None:
    """Закрыть самый ранний открытый план, которому соответствует действие."""
    if not action.is_effective or action.cancels_id:
        return None
    animal = action.animal
    open_plans = VetSchedule.objects.filter(
        tenant_id=action.tenant_id,
        action_type=action.action_type,
        status__in=[VetSchedule.Status.PLANNED, VetSchedule.Status.OVERDUE],
        scheduled_date__lte=action.event_date + timedelta(days=EARLY_DAYS),
    ).filter(Q(animal=animal) | Q(animal__isnull=True, housing_group_id=animal.current_group_id))
    if action.drug_id:
        open_plans = open_plans.filter(Q(drug__isnull=True) | Q(drug_id=action.drug_id))
    plan = open_plans.order_by("scheduled_date").first()
    if plan is None:
        return None
    plan.status = VetSchedule.Status.COMPLETED
    plan.completed_action = action
    plan.save(update_fields=["status", "completed_action", "updated_at"])
    return plan


def mark_overdue(today) -> list[VetSchedule]:
    """Перевести просроченные планы в overdue; вернуть только НОВЫЕ просрочки."""
    newly = list(
        VetSchedule.objects.filter(status=VetSchedule.Status.PLANNED, scheduled_date__lt=today)
        .select_related("animal__species", "housing_group", "tenant")
    )
    if newly:
        VetSchedule.objects.filter(pk__in=[p.pk for p in newly]).update(status=VetSchedule.Status.OVERDUE)
    return newly
