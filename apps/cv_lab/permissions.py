"""
Права лаборатории CV (датасеты, прогоны, обучение и дообучение) — по единой
матрице RBAC: cv_lab:read / cv_lab:write (администратор и владелец).
Изоляция хозяйств — queryset + has_object_permission.
"""
from __future__ import annotations

from django.utils.translation import gettext_lazy
from rest_framework.permissions import SAFE_METHODS, BasePermission

from apps.accounts.permissions import user_has_permission


def is_lab_admin(user) -> bool:
    return bool(user and user.is_authenticated and user_has_permission(user, "cv_lab:write"))


class LabAdminPermission(BasePermission):
    message = gettext_lazy("Раздел «Лаборатория CV» доступен администратору и владельцу хозяйства.")

    def has_permission(self, request, view):
        perm = "cv_lab:read" if request.method in SAFE_METHODS else "cv_lab:write"
        return user_has_permission(request.user, perm)

    def has_object_permission(self, request, view, obj):
        obj_tenant_id = getattr(obj, "tenant_id", None)
        if obj_tenant_id is None:
            return True  # общие (вендорские) датасеты и модели — только чтение по queryset
        return obj_tenant_id == getattr(request.user, "tenant_id", None)
