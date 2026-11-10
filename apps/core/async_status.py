"""
Статус фоновой задачи для опроса со страницы (импорт, PDF).

Раньше было два почти одинаковых механизма с разными ключами и правилами
доступа (.full-review 1A M-18). Здесь один: статус хранится в кэше, привязан к
владельцу (пользователь и/или хозяйство) и отдаётся только ему — чужой ключ
выглядит как «не найдено».

    set_status(key, {"status": "processing", "message": "..."}, user_id=..., tenant_id=...)
    get_status_for(key, user)  → dict без служебных полей или None
"""
from __future__ import annotations

from django.core.cache import cache

PREFIX = "task_status:"
TTL = 3600
_OWNER_FIELDS = ("user_id", "tenant_id")


def set_status(key: str, payload: dict, *, user_id=None, tenant_id=None) -> None:
    """Записать статус; владелец сохраняется из предыдущей записи, если не задан."""
    previous = cache.get(PREFIX + key) or {}
    owner = {
        "user_id": str(user_id) if user_id is not None else previous.get("user_id"),
        "tenant_id": str(tenant_id) if tenant_id is not None else previous.get("tenant_id"),
    }
    cache.set(PREFIX + key, {**payload, **owner}, TTL)


def get_status(key: str) -> dict | None:
    return cache.get(PREFIX + key)


def get_status_for(key: str, user) -> dict | None:
    """Статус для пользователя: только своя задача (по user_id или хозяйству)."""
    data = get_status(key)
    if data is None:
        return None
    if data.get("user_id") and data["user_id"] != str(user.pk):
        return None
    if data.get("tenant_id") and data["tenant_id"] != str(getattr(user, "tenant_id", "")):
        return None
    return {k: v for k, v in data.items() if k not in _OWNER_FIELDS}


def delete(key: str) -> None:
    cache.delete(PREFIX + key)
