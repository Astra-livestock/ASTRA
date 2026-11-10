from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import VeterinaryAction


@receiver(post_save, sender=VeterinaryAction)
def close_vet_schedule(sender, instance, created, **kwargs):
    """Новое ветдействие закрывает соответствующий план (если он есть)."""
    if created:
        from .services import complete_matching_schedule

        complete_matching_schedule(instance)
