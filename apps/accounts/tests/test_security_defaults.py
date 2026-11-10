"""
Безопасные значения по умолчанию (.full-review S-H3, S-H4, S-H5, A-H7, D-H1, F-M1).
"""
import pytest
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import Client, override_settings
from rest_framework.test import APIClient

from apps.accounts.models import Tenant, User, UserActionLog
from apps.accounts.tests.factories import TenantFactory, UserFactory


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.mark.django_db
class TestLoginBruteForce:
    @pytest.fixture(autouse=True)
    def _low_limit(self, settings):
        settings.LOGIN_MAX_FAILURES = 3

    def test_web_login_locks_after_failures_even_with_right_password(self):
        user = UserFactory(email="victim@farm.ru")
        user.set_password("Correct-Horse-42")
        user.save()
        client = Client()
        for _ in range(3):
            client.post("/accounts/login/", {"username": "victim@farm.ru", "password": "wrong"})
        resp = client.post("/accounts/login/", {"username": "victim@farm.ru", "password": "Correct-Horse-42"})
        assert resp.status_code == 200
        assert "Слишком много неудачных попыток" in resp.content.decode()
        assert "_auth_user_id" not in client.session

    def test_api_login_locks_and_failures_are_audited(self):
        UserFactory(email="api@farm.ru")
        api = APIClient()
        for _ in range(3):
            api.post("/api/auth/login/", {"email": "api@farm.ru", "password": "bad"}, format="json")
        resp = api.post("/api/auth/login/", {"email": "api@farm.ru", "password": "bad"}, format="json")
        assert "Слишком много" in str(resp.json())
        assert UserActionLog.objects.filter(action="login_failed").count() >= 3

    def test_success_resets_counter(self):
        user = UserFactory(email="ok@farm.ru")
        user.set_password("Correct-Horse-42")
        user.save()
        client = Client()
        for _ in range(2):
            client.post("/accounts/login/", {"username": "ok@farm.ru", "password": "wrong"})
        client.post("/accounts/login/", {"username": "ok@farm.ru", "password": "Correct-Horse-42"})
        client.logout()
        for _ in range(2):
            client.post("/accounts/login/", {"username": "ok@farm.ru", "password": "wrong"})
        resp = client.post("/accounts/login/", {"username": "ok@farm.ru", "password": "Correct-Horse-42"})
        assert resp.status_code == 302


@pytest.mark.django_db
class TestRegistration:
    PAYLOAD = {
        "last_name": "Иванов", "first_name": "Пётр", "email": "new@farm.ru",
        "password1": "Strong-Pass-2026", "password2": "Strong-Pass-2026",
    }

    def test_single_tenant_registration_works(self):
        tenant = TenantFactory()
        Client().post("/accounts/register/", self.PAYLOAD)
        user = User.objects.get(email="new@farm.ru")
        assert user.tenant == tenant and not user.is_active

    def test_closed_when_several_tenants(self):
        TenantFactory()
        TenantFactory()
        resp = Client().post("/accounts/register/", self.PAYLOAD)
        assert not User.objects.filter(email="new@farm.ru").exists()
        assert "регистрация на этом сервере закрыта" in resp.content.decode().lower()

    def test_weak_password_rejected(self):
        TenantFactory()
        Client().post("/accounts/register/", {**self.PAYLOAD, "password1": "1234567890", "password2": "1234567890"})
        assert not User.objects.filter(email="new@farm.ru").exists()


@pytest.mark.django_db
def test_admin_user_create_applies_password_validators():
    admin = UserFactory(role="admin")
    client = Client()
    client.force_login(admin)
    client.post("/admin-panel/users/create/", {"email": "w@farm.ru", "password": "qwertyuiop", "role": "viewer"})
    assert not User.objects.filter(email="w@farm.ru").exists()


@pytest.mark.django_db
class TestManagementCommands:
    def test_init_farm_requires_password_without_tty(self, monkeypatch):
        monkeypatch.delenv("INIT_FARM_PASSWORD", raising=False)
        with pytest.raises(CommandError):
            call_command("init_farm", "--email", "boss@farm.ru")

    def test_init_farm_rejects_weak_password(self):
        with pytest.raises(CommandError):
            call_command("init_farm", "--email", "boss@farm.ru", "--password", "changeme1234")

    def test_init_farm_creates_admin(self):
        call_command("init_farm", "--name", "Ферма", "--email", "boss@farm.ru", "--password", "Strong-Pass-2026")
        user = User.objects.get(email="boss@farm.ru")
        assert user.role == "admin" and user.tenant.name == "Ферма"

    @override_settings(DEBUG=False)
    def test_seed_refuses_in_production_without_flag(self):
        with pytest.raises(CommandError):
            call_command("seed_test_data")

    @override_settings(DEBUG=False)
    def test_seed_only_if_empty_does_not_touch_existing_data(self):
        Tenant.objects.create(name="Рабочая ферма")
        call_command("seed_test_data", "--only-if-empty", "--allow-demo-passwords")
        assert not User.objects.filter(email="admin@astra.local").exists()


@pytest.mark.django_db
def test_health_celery_check_is_cached(monkeypatch):
    from apps.monitoring.views import HealthCheckView

    calls = {"n": 0}

    def fake_ping(self):
        calls["n"] += 1
        return {"status": "ok", "workers": 1}

    monkeypatch.setattr(HealthCheckView, "_ping_celery", fake_ping)
    client = Client()
    client.get("/api/health/")
    client.get("/api/health/")
    assert calls["n"] == 1


def test_livez_exempt_from_https_redirect():
    """prod.py: /api/livez/ не редиректится на HTTPS (healthcheck контейнера)."""
    import re
    from pathlib import Path

    from django.conf import settings

    source = (Path(settings.BASE_DIR) / "config" / "settings" / "prod.py").read_text(encoding="utf-8")
    patterns = re.search(r"SECURE_REDIRECT_EXEMPT = \[(.*?)\]", source).group(1)
    assert any(re.match(p.strip()[2:-1], "api/livez/") for p in patterns.split(","))
