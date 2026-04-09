from django.contrib.auth import logout
from django.contrib.auth.views import LoginView
from django.shortcuts import redirect
from django.urls import path
from django.views import View


class WebLogoutView(View):
    """Logout по GET или POST — редирект на логин."""

    def get(self, request):
        return self._logout(request)

    def post(self, request):
        return self._logout(request)

    def _logout(self, request):
        logout(request)
        return redirect("web_login")


urlpatterns = [
    path(
        "accounts/login/",
        LoginView.as_view(template_name="accounts/login.html"),
        name="web_login",
    ),
    path(
        "accounts/logout/",
        WebLogoutView.as_view(),
        name="web_logout",
    ),
]
