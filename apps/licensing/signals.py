"""
Сигналы licensing: моментальная инвалидация кеша TokenBlacklist (§5.3).

Без инвалидации новый jti ждёт 5 минут до истечения Redis-TTL — это окно
уязвимости для support/temp_admin токенов. Сигнал закрывает его.
"""
from django.core.cache import cache
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from apps.accounts.authentication import _BLACKLIST_CACHE_PREFIX  # единый префикс (A-23)

from .models import TokenBlacklist


def _invalidate(jti):
    cache.set(f"{_BLACKLIST_CACHE_PREFIX}{jti}", "1", 3600)


@receiver(post_save, sender=TokenBlacklist)
def on_blacklist_created(sender, instance, created, **kwargs):
    if created:
        _invalidate(str(instance.jti))


@receiver(post_delete, sender=TokenBlacklist)
def on_blacklist_deleted(sender, instance, **kwargs):
    # Удалили запись — пересчитаем на следующем запросе.
    cache.delete(f"{_BLACKLIST_CACHE_PREFIX}{instance.jti}")
