"""
Укрепление безопасности.
"""
import io
import zipfile

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.test import Client, override_settings
from rest_framework.test import APIClient

from apps.accounts.models import UserActionLog
from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.tests.factories import AnimalFactory


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


def _jwt_login(email, password):
    api = APIClient()
    resp = api.post("/api/auth/login/", {"email": email, "password": password}, format="json")
    assert resp.status_code == 200, resp.content
    return resp.json()


@pytest.mark.django_db
class TestTokens:
    def test_logout_revokes_access_token_too(self):
        user = UserFactory(email="t@farm.ru")
        user.set_password("Strong-Pass-2026")
        user.save()
        tokens = _jwt_login("t@farm.ru", "Strong-Pass-2026")
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
        assert api.get("/api/auth/me/").status_code == 200
        assert api.post("/api/auth/logout/", {"refresh": tokens["refresh"]}, format="json").status_code == 205
        cache.clear()
        assert api.get("/api/auth/me/").status_code == 401

    def test_cannot_logout_with_foreign_refresh(self):
        a = UserFactory(email="a@farm.ru")
        a.set_password("Strong-Pass-2026")
        a.save()
        b = UserFactory(email="b@farm.ru")
        b.set_password("Strong-Pass-2026")
        b.save()
        ta, tb = _jwt_login("a@farm.ru", "Strong-Pass-2026"), _jwt_login("b@farm.ru", "Strong-Pass-2026")
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {ta['access']}")
        resp = api.post("/api/auth/logout/", {"refresh": tb["refresh"]}, format="json")
        assert resp.status_code == 400

    @override_settings(SUPPORT_JWT_SIGNING_KEY="support-key-for-tests-0123456789")
    def test_support_token_needs_its_own_key(self):
        tenant = TenantFactory()
        out = io.StringIO()
        call_command("issue_support_token", "--email", "help@vendor.ru", "--role", "support",
                     "--tenant", str(tenant.id), stdout=out)
        token = out.getvalue().strip().splitlines()[-1]
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        assert api.get("/api/auth/me/").status_code == 200

        # тот же служебный пользователь с обычным токеном (подписан SECRET_KEY) — отказ
        from rest_framework_simplejwt.tokens import AccessToken

        from apps.accounts.models import User

        ordinary = AccessToken.for_user(User.objects.get(email="help@vendor.ru"))
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {ordinary}")
        assert api.get("/api/auth/me/").status_code == 401

        forged = AccessToken.for_user(UserFactory(role="admin"))
        forged["scope"] = "support"
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {forged}")
        assert api.get("/api/auth/me/").status_code == 401

    @override_settings(SUPPORT_JWT_SIGNING_KEY="support-key-for-tests-0123456789")
    def test_support_command_does_not_hijack_real_user(self):
        real = UserFactory(role="vet", email="doctor@farm.ru")
        with pytest.raises(CommandError):
            call_command("issue_support_token", "--email", "doctor@farm.ru", "--role", "temp_admin",
                         "--tenant", str(real.tenant_id))
        real.refresh_from_db()
        assert real.role == "vet"


@pytest.mark.django_db
class TestWebSession:
    def test_logout_requires_post(self):
        user = UserFactory()
        web = Client()
        web.force_login(user)
        assert web.get("/accounts/logout/").status_code == 405
        assert web.post("/accounts/logout/").status_code == 302
        assert UserActionLog.objects.filter(user=user, action="logout").exists()

    def test_notification_actions_require_post(self):
        user = UserFactory()
        web = Client()
        web.force_login(user)
        assert web.get("/notifications/read-all/").status_code == 405

    def test_password_change(self):
        user = UserFactory(email="p@farm.ru")
        user.set_password("Old-Pass-2026x")
        user.save()
        web = Client()
        web.force_login(user)
        resp = web.post("/accounts/password/change/", {
            "old_password": "Old-Pass-2026x", "new_password1": "New-Pass-2027y", "new_password2": "New-Pass-2027y",
        })
        assert resp.status_code == 302
        user.refresh_from_db()
        assert user.check_password("New-Pass-2027y")

    def test_inactive_tenant_is_locked_out(self):
        user = UserFactory()
        user.tenant.is_active = False
        user.tenant.save()
        web = Client()
        web.force_login(user)
        resp = web.get("/animals/")
        # сессия больше не признаётся (backend) → на вход; либо 403 от middleware
        assert resp.status_code in (302, 403) and "/animals/" not in resp.get("Location", "/x")[:9]
        api = APIClient()
        api.force_authenticate(user=user)
        assert api.get("/api/animals/").status_code == 403

    def test_tenant_api_cannot_reactivate_or_add_unknown_modules(self):
        admin = UserFactory(role="admin")
        api = APIClient()
        api.force_authenticate(user=admin)
        resp = api.patch("/api/tenant/", {"species_modules": ["species_unicorn"]}, format="json")
        assert resp.status_code == 400
        api.patch("/api/tenant/", {"is_active": False}, format="json")
        admin.tenant.refresh_from_db()
        assert admin.tenant.is_active is True

    def test_web_login_is_audited(self):
        user = UserFactory(email="w@farm.ru")
        user.set_password("Strong-Pass-2026")
        user.save()
        Client().post("/accounts/login/", {"username": "w@farm.ru", "password": "Strong-Pass-2026"})
        assert UserActionLog.objects.filter(user=user, action="login").exists()


@pytest.mark.django_db
def test_security_headers_present():
    resp = Client().get("/accounts/login/")
    csp = resp["Content-Security-Policy"]
    assert "default-src 'self'" in csp and "cdn.jsdelivr" not in csp and "frame-ancestors 'none'" in csp
    assert "script-src 'self' 'nonce-" in csp and "'unsafe-inline'" not in csp.split("; ")[1]
    assert resp["Referrer-Policy"] == "same-origin"
    assert "camera=(self)" in resp["Permissions-Policy"]
    assert "cdn.jsdelivr.net" not in resp.content.decode()  # библиотеки локальные


@pytest.mark.django_db
def test_exports_neutralise_formulas():
    from apps.core.exports import animal_row, safe_cell

    assert safe_cell("=HYPERLINK(\"http://x\")") == "'=HYPERLINK(\"http://x\")"
    assert safe_cell("@SUM(A1)") == "'@SUM(A1)"
    assert safe_cell("-12.5") == "-12.5"
    animal = AnimalFactory(name="=cmd|' /C calc'!A0")
    assert animal_row(animal)[1].startswith("'=")

    admin = UserFactory(role="admin", tenant=animal.tenant)
    web = Client()
    web.force_login(admin)
    body = b"".join(web.get("/export/file/?format=csv").streaming_content).decode("utf-8-sig")
    assert "'=cmd" in body


class TestUploadValidation:
    def test_fake_pdf_rejected(self):
        from django.core.exceptions import ValidationError

        from apps.core.validators import validate_attachment_signature

        with pytest.raises(ValidationError):
            validate_attachment_signature(SimpleUploadedFile("evil.pdf", b"<html><script>"))
        validate_attachment_signature(SimpleUploadedFile("ok.pdf", b"%PDF-1.7 ..."))
        with pytest.raises(ValidationError):
            validate_attachment_signature(SimpleUploadedFile("t.txt", b"MZ\x00\x00binary"))

    def test_excel_zip_bomb_rejected(self, monkeypatch):
        from apps.core import importers

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/big.xml", b"0" * (3 * 1024 * 1024))
        monkeypatch.setattr(importers, "MAX_UNPACKED_BYTES", 1024 * 1024)
        with pytest.raises(importers.ImportFormatError):
            importers.parse_excel(buf.getvalue())


def test_service_worker_does_not_cache_lookups():
    from pathlib import Path

    from django.conf import settings

    sw = (Path(settings.BASE_DIR) / "static" / "pwa" / "service-worker.js").read_text(encoding="utf-8")
    assert "RUNTIME_CACHE).then((c) => c.put" not in sw
    assert "/m/lookup/" not in sw.split("Результаты поиска")[0] or "НЕ кэшируются" in sw


@pytest.mark.django_db
@override_settings(DEBUG=False)
def test_insecure_defaults_detected(monkeypatch):
    from django.conf import settings

    from apps.monitoring.checks import insecure_defaults

    demo = UserFactory(email="admin@astra.local")
    demo.set_password("testpass123")
    demo.save()
    monkeypatch.setitem(settings.DATABASES["default"], "PASSWORD", "astra_db_password")
    found = insecure_defaults()
    assert any("PostgreSQL" in f for f in found)
    assert any("testpass123" in f for f in found)
