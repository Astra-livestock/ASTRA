"""
Сигналы apps.finance — автоматическое создание CostEntry из событий.

Источники:
    - apps.veterinary.VeterinaryAction (post_save) → CostEntry с amount=0
      и описанием "ветеринарное действие". Деньги (стоимость препарата)
      оператор корректирует вручную; событие создаётся сразу для трассируемости.
    - apps.events.CullingDecision (post_save) → CostEntry death_loss с amount=0;
      владелец заполняет балансовую стоимость через correction.

Принцип: сигналы намеренно создают entry с amount=0 — это аудиторский
маркер «событие должно отразиться в финансах». Реальные суммы вводятся
оператором или подтягиваются из связанных документов.
"""
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils.translation import gettext


@receiver(post_save, sender="veterinary.VeterinaryAction")
def vet_action_to_cost(sender, instance, created, **kwargs):
    if not created or not instance.is_effective:
        return
    from apps.finance.services import record_vet_cost

    record_vet_cost(
        tenant=instance.tenant,
        animal=instance.animal,
        amount=0,  # реальная стоимость заполняется оператором через correction
        currency=getattr(instance.tenant, "default_currency", None) or "RUB",
        event_date=instance.event_date,
        description=gettext("Ветеринарное действие: {action} ({drug})").format(
            action=instance.get_action_type_display(),
            drug=instance.drug.name if instance.drug else gettext("без препарата"),
        ),
        source_type="vet_action",
        source_id=instance.id,
        idempotency_key=instance.id,  # детерминированный ключ — повторный сигнал не дублирует
    )


@receiver(post_save, sender="events.CullingDecision")
def culling_to_loss(sender, instance, created, **kwargs):
    if not created or not instance.is_effective:
        return
    from apps.finance.services import record_death_loss

    record_death_loss(
        tenant=instance.tenant,
        animal=instance.animal,
        amount=0,  # балансовую стоимость вводит оператор
        currency=getattr(instance.tenant, "default_currency", None) or "RUB",
        event_date=instance.event_date,
        description=gettext("Выбраковка: {reason}").format(reason=instance.get_reason_display()),
        source_type="culling_decision",
        source_id=instance.id,
        idempotency_key=instance.id,
    )
