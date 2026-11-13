"""
Учётные записи, оставшиеся ветки: аудит в админке только для чтения,
служебные токены, блокировка входа при недоступном кэше, init_farm,
менеджер суперпользователя, отключённое хозяйство и обслуживание,
права RBAC, сериализаторы и API выхода, пользователей и аудита.
"""
import io
from types import SimpleNamespace
from unittest import mock

import pytest
from django.contrib.admin.sites import site
from django.contrib.auth.models import AnonymousUser
from django.core.management import CommandError, call_command
from rest_framework.test import APIClient
from rest_framework_simplejwt.exceptions import AuthenticationFailed
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from apps.accounts import authentication, login_guard
from apps.accounts.forms import RegistrationForm
from apps.accounts.management.commands.init_farm import Command as InitFarm
from apps.accounts.middleware import load_tenant
from apps.accounts.models import Tenant, User, UserActionLog
from apps.accounts.permissions import RBACPermission, TenantPermission, permissions_for, user_has_permission
from apps.accounts.serializers import TenantSerializer, UserCreateSerializer, UserSerializer
from apps.accounts.services import get_client_ip
from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.accounts.tests.tokens import bearer_token

pytestmark = pytest.mark.django_db


def api_for(user):
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {bearer_token(user)}")
    return api


class TestAdminAndModels:
    def test_audit_log_admin_is_read_only(self, rf):
        model_admin = site._registry[UserActionLog]
        request = rf.get("/")
        assert not model_admin.has_add_permission(request)
        assert not model_admin.has_change_permission(request)
        assert not model_admin.has_delete_permission(request)

    def test_log_str(self):
        log = UserActionLog.objects.create(user=UserFactory(), action="login")
        assert "login" in str(log)

    def test_superuser_flags_required(self):
        with pytest.raises(ValueError, match="is_staff"):
            User.objects.create_superuser("a@b.c", "x" * 12, is_staff=False)
        with pytest.raises(ValueError, match="is_superuser"):
            User.objects.create_superuser("a@b.c", "x" * 12, is_superuser=False)


class TestSupportTokens:
    def test_no_signing_key(self, settings):
        settings.SUPPORT_JWT_SIGNING_KEY = ""
        assert authentication.support_token_backend() is None
        assert authentication.BlacklistAwareJWTAuthentication()._validate_support_token(b"x") is None

    def test_wrong_scope_rejected(self):
        backend = authentication.support_token_backend()
        token = AccessToken.for_user(UserFactory())
        token["scope"] = "other"
        raw = backend.encode(token.payload)
        assert authentication.BlacklistAwareJWTAuthentication()._validate_support_token(raw) is None

    def test_support_token_for_regular_user(self):
        auth = authentication.BlacklistAwareJWTAuthentication()
        user = UserFactory(role="admin")
        token = AccessToken.for_user(user)
        token.support_verified = True
        with pytest.raises(AuthenticationFailed):
            auth.get_user(token)


class TestLoginGuard:
    def test_broken_cache_never_blocks(self):
        with mock.patch.object(login_guard, "cache") as cache:
            cache.get.side_effect = cache.add.side_effect = cache.delete.side_effect = ConnectionError
            assert login_guard.is_locked(None, "a@b.c") is False
            assert login_guard._incr("k", 10) == 0
            user = UserFactory()
            login_guard.on_login_success(None, request=None, user=user)

    def test_audit_failure_is_logged(self):
        with mock.patch.object(UserActionLog.objects, "create", side_effect=RuntimeError("db")):
            login_guard.on_login_failed(None, {"email": "a@b.c"}, request=None)


class TestInitFarm:
    def test_interactive_password_mismatch(self):
        with mock.patch.object(InitFarm, "stdin_isatty", return_value=True), \
                mock.patch("getpass.getpass", side_effect=["Pass-word-123", "other"]), \
                pytest.raises(CommandError, match="не совпадают"):
            call_command("init_farm", email="new@farm.local", stdout=io.StringIO())

    def test_existing_user(self):
        UserFactory(email="busy@farm.local")
        with pytest.raises(CommandError, match="уже существует"):
            call_command("init_farm", email="busy@farm.local", password="Pass-word-123")


class TestMiddleware:
    def test_disabled_farm_logs_out(self, rf):
        # вход в сессию уже закрыт бэкендом; middleware — вторая линия для живой сессии
        from django.contrib.sessions.backends.cache import SessionStore

        from apps.accounts.middleware import TenantMiddleware

        user = UserFactory(role="admin")
        Tenant.objects.filter(pk=user.tenant_id).update(is_active=False)
        middleware = TenantMiddleware(lambda request: None)
        for path, marker in (("/animals/", b"<"), ("/api/animals/", b'"detail"')):
            request = rf.get(path)
            request.user, request.session = user, SessionStore()
            resp = middleware(request)
            assert resp.status_code == 403 and marker in resp.content

    def test_maintenance_blocks_writes(self, client):
        user = UserFactory(role="admin", tenant=TenantFactory(maintenance_mode=True))
        client.force_login(user)
        assert client.post("/animals/new/").status_code == 503
        assert client.post("/api/animals/", {}).status_code == 503

    def test_load_tenant(self, rf):
        request = rf.get("/")
        request.tenant = sentinel = object()
        assert load_tenant(request) is sentinel
        request = rf.get("/")
        request.user = SimpleNamespace(is_authenticated=True, tenant_id="00000000-0000-0000-0000-000000000000")
        assert load_tenant(request) is None


class TestRbacViewMixin:
    def test_page_without_permission_setting(self, rf):
        from django.views import View

        from apps.accounts.decorators import RbacViewMixin

        class Page(RbacViewMixin, View):
            def get(self, request):
                return None

        request = rf.get("/")
        request.user = UserFactory(role="admin")
        assert Page.as_view()(request).status_code == 403


class TestPermissions:
    def test_anonymous_and_unconfigured(self, rf):
        request = rf.get("/")
        request.user = AnonymousUser()
        assert TenantPermission().has_permission(request, None) is True
        assert RBACPermission().has_permission(request, None) is False
        assert user_has_permission(None, "animal:read") is False
        request.user = UserFactory(role="admin")
        assert RBACPermission().has_permission(request, SimpleNamespace()) is False

    def test_temp_admin_has_admin_rights(self):
        user = UserFactory(role="temp_admin")
        assert user_has_permission(user, "anything:at_all")
        assert permissions_for(user) == permissions_for(UserFactory(role="admin"))


class TestSerializersAndForms:
    def test_tenant_modules_deduplicated(self):
        tenant = TenantFactory()
        serializer = TenantSerializer(tenant, data={"species_modules": ["species_mrs", "species_mrs"]}, partial=True)
        assert serializer.is_valid(), serializer.errors
        assert serializer.validated_data["species_modules"] == ["species_mrs"]

    def test_role_and_email_checks(self):
        user = UserFactory()
        assert not UserSerializer(user, data={"role": "support"}, partial=True).is_valid()
        # точный дубль отсекает UniqueValidator модели, регистр — validate_email
        serializer = UserCreateSerializer(data={"email": user.email.upper(), "password": "Pass-word-123",
                                                "role": "viewer"})
        assert not serializer.is_valid() and "email" in serializer.errors

    def test_registration_form(self):
        user = UserFactory()
        form = RegistrationForm(data={"email": user.email.upper(), "first_name": "A", "last_name": "B",
                                      "password1": "Pass-word-123", "password2": "Pass-word-321"})
        assert not form.is_valid()
        assert "email" in form.errors and "password2" in form.errors

    def test_client_ip_from_proxy(self, rf, settings):
        settings.TRUST_X_REAL_IP = True
        assert get_client_ip(rf.get("/", HTTP_X_REAL_IP=" 10.0.0.7 ")) == "10.0.0.7"
        assert get_client_ip(rf.get("/", REMOTE_ADDR="10.0.0.1")) == "10.0.0.1"


class TestApi:
    def test_logout_errors(self):
        user = UserFactory(role="admin")
        api = api_for(user)
        assert api.post("/api/auth/logout/", {}).status_code == 400
        assert api.post("/api/auth/logout/", {"refresh": "garbage"}).status_code == 400
        other = str(RefreshToken.for_user(UserFactory()))
        assert api.post("/api/auth/logout/", {"refresh": other}).status_code == 400

    def test_without_tenant_lists_are_empty(self):
        user = UserFactory(role="admin", tenant=None)
        api = api_for(user)
        assert api.get("/api/users/").json()["count"] == 0
        assert api.get("/api/audit-log/").json()["count"] == 0

    def test_deactivate_user(self):
        admin = UserFactory(role="admin")
        target = UserFactory(tenant=admin.tenant)
        api = api_for(admin)
        assert api.delete(f"/api/users/{target.pk}/").status_code == 204
        target.refresh_from_db()
        assert not target.is_active
        assert UserActionLog.objects.filter(action="user_deleted", object_id=target.pk).exists()
        assert api.get("/api/audit-log/").json()["count"] >= 1
