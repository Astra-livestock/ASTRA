"""
Декораторы для web-views — замена @login_required на role-based доступ.
"""
from functools import wraps

from django.http import HttpResponseForbidden
from django.utils.translation import gettext


def role_required(*roles):
    """
    Декоратор для web-views: проверяет аутентификацию и роль.

    @role_required("admin", "zootech")
    def animal_create(request):
        ...
    """
    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                from django.contrib.auth.views import redirect_to_login
                return redirect_to_login(request.get_full_path())
            if request.user.role not in roles and request.user.role != "temp_admin":
                return HttpResponseForbidden(gettext("Недостаточно прав для данной операции."))
            return view_func(request, *args, **kwargs)
        return wrapper
    return decorator


def permission_required(permission: str):
    """
    Web-аналог RBACPermission: доступ по праву из RBAC_MATRIX
    (apps/accounts/permissions.py) — те же правила, что у REST API.

    @permission_required("animal:write")
    def animal_create(request):
        ...
    """
    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            from .permissions import user_has_permission

            if not request.user.is_authenticated:
                from django.contrib.auth.views import redirect_to_login
                return redirect_to_login(request.get_full_path())
            if not user_has_permission(request.user, permission):
                return HttpResponseForbidden(gettext("Недостаточно прав для данной операции."))
            return view_func(request, *args, **kwargs)
        wrapper.required_permission = permission
        return wrapper
    return decorator


class RbacViewMixin:
    """
    Права для class-based страниц по единой матрице RBAC: GET/HEAD/OPTIONS —
    read_permission, остальные методы — write_permission. Неавторизованный —
    на страницу входа, без права — 403.
    """

    read_permission: str = ""
    write_permission: str = ""

    def dispatch(self, request, *args, **kwargs):
        from django.contrib.auth.views import redirect_to_login

        from .permissions import user_has_permission

        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        safe = request.method in ("GET", "HEAD", "OPTIONS")
        perm = self.read_permission if safe else (self.write_permission or self.read_permission)
        if not perm or not user_has_permission(request.user, perm):
            return HttpResponseForbidden(gettext("Недостаточно прав для этой операции."))
        return super().dispatch(request, *args, **kwargs)
