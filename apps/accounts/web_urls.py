from django.contrib.auth import logout
from django.contrib.auth.views import LoginView
from django.shortcuts import redirect
from django.urls import path
from django.views import View

from .web_views import (
    admin_settings_view,
    admin_user_create_view,
    admin_user_update_view,
    admin_users_view,
    approve_user_view,
    pending_users_view,
    register_pending_view,
    register_view,
    reject_user_view,
)


class WebLogoutView(View):
    """Logout по GET или POST — редирект на логин."""

    def get(self, request):
        return self._logout(request)

    def post(self, request):
        return self._logout(request)

    def _logout(self, request):
        logout(request)
        return redirect("web_login")


class RateLimitedLoginView(LoginView):
    """Вход с понятным сообщением при блокировке (apps/accounts/login_guard.py)."""

    template_name = "accounts/login.html"

    def form_invalid(self, form):
        locked = getattr(self.request, "_login_locked", False)
        return self.render_to_response(self.get_context_data(form=form, login_locked=locked))


urlpatterns = [
    path("accounts/login/", RateLimitedLoginView.as_view(), name="web_login"),
    path(
        "accounts/logout/",
        WebLogoutView.as_view(),
        name="web_logout",
    ),
    path("accounts/register/", register_view, name="web_register"),
    path("accounts/register/pending/", register_pending_view, name="register_pending"),
    path("accounts/pending-users/", pending_users_view, name="pending_users"),
    path("accounts/pending-users/<uuid:user_id>/approve/", approve_user_view, name="approve_user"),
    path("accounts/pending-users/<uuid:user_id>/reject/", reject_user_view, name="reject_user"),
    # Встроенная админ-панель
    path("admin-panel/users/", admin_users_view, name="admin_users"),
    path("admin-panel/users/create/", admin_user_create_view, name="admin_user_create"),
    path("admin-panel/users/<uuid:user_id>/update/", admin_user_update_view, name="admin_user_update"),
    path("admin-panel/settings/", admin_settings_view, name="admin_settings"),
]
