"""
Права подсистемы камер — по единой матрице RBAC (apps.accounts.permissions):
camera:read — каталог, сессии, снимки; camera:write — съёмка и запись;
camera:manage — регистрация камер и архивирование. Изоляция хозяйств —
queryset + has_object_permission.
"""
from __future__ import annotations

import hmac

from django.conf import settings
from rest_framework.permissions import SAFE_METHODS, BasePermission

from apps.accounts.permissions import user_has_permission


def _same_tenant(request, obj) -> bool:
    request_tenant_id = getattr(getattr(request, "user", None), "tenant_id", None)
    obj_tenant_id = getattr(obj, "tenant_id", None)
    return request_tenant_id is not None and obj_tenant_id == request_tenant_id


class CameraAccessPermission(BasePermission):
    def has_permission(self, request, view):
        perm = "camera:read" if request.method in SAFE_METHODS else "camera:write"
        return user_has_permission(request.user, perm)

    def has_object_permission(self, request, view, obj):
        return _same_tenant(request, obj)


class CameraAdminPermission(BasePermission):
    """Регистрация и архивирование камер."""

    def has_permission(self, request, view):
        perm = "camera:read" if request.method in SAFE_METHODS else "camera:manage"
        return user_has_permission(request.user, perm)

    def has_object_permission(self, request, view, obj):
        return _same_tenant(request, obj)


class AgentTokenPermission(BasePermission):
    """Локальный агент камер: заголовок X-Agent-Token = CAMERA_AGENT_TOKEN (без пользователя и JWT)."""

    def has_permission(self, request, view):
        expected = getattr(settings, "CAMERA_AGENT_TOKEN", "") or ""
        provided = request.headers.get("X-Agent-Token", "")
        return bool(expected) and hmac.compare_digest(expected, provided)
