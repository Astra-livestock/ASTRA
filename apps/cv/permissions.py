"""Права подсистемы CV — по единой матрице RBAC (cv:read, cv:write, cv:manage)."""
from __future__ import annotations

from rest_framework.permissions import SAFE_METHODS, BasePermission

from apps.accounts.permissions import user_has_permission


class CvAccessPermission(BasePermission):
    def has_permission(self, request, view):
        perm = "cv:read" if request.method in SAFE_METHODS else "cv:write"
        return user_has_permission(request.user, perm)

    def has_object_permission(self, request, view, obj):
        tenant_id = getattr(obj, "tenant_id", None)
        return tenant_id is None or tenant_id == getattr(request.user, "tenant_id", None)


class CvAdminPermission(BasePermission):
    """Реестр моделей: чтение — cv:read, изменение — cv:manage."""

    def has_permission(self, request, view):
        perm = "cv:read" if request.method in SAFE_METHODS else "cv:manage"
        return user_has_permission(request.user, perm)
