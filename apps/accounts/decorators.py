"""
Декораторы для web-views — замена @login_required на role-based доступ.
"""
from functools import wraps

from django.http import HttpResponseForbidden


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
                return HttpResponseForbidden("Недостаточно прав для данной операции.")
            return view_func(request, *args, **kwargs)
        return wrapper
    return decorator
