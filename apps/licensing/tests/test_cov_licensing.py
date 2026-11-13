"""
Лицензирование, оставшиеся ветки: API лицензии и функций, модули хозяйства
по лицензии, ошибки выдачи служебного токена, отзыв и снятие отзыва.
"""
import io
import uuid
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.authentication import _BLACKLIST_CACHE_PREFIX
from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.licensing.models import License, TokenBlacklist
from apps.licensing.services import allowed_species_codes, enabled_species_modules

pytestmark = pytest.mark.django_db


def license_for(tenant, features):
    return License.objects.create(tenant=tenant, key=uuid.uuid4().hex, features=features,
                                  expires_at=timezone.now() + timedelta(days=30))


class TestApi:
    def test_license_and_features(self):
        tenant = TenantFactory(species_modules=["species_mrs", "species_equine"])
        lic = license_for(tenant, ["species_mrs"])
        api = APIClient()
        api.force_authenticate(UserFactory(role="admin", tenant=tenant))
        assert api.get("/api/license/").json()["tier"] == lic.tier and str(lic).startswith("License")
        assert api.get("/api/license/features/").json() == {"features": ["species_mrs"]}
        api.force_authenticate(UserFactory(role="admin", tenant=None))
        assert api.get("/api/license/features/").json() == {"features": []}


class TestModules:
    def test_license_narrows_modules(self):
        tenant = TenantFactory(species_modules=["species_mrs", "species_equine"])
        license_for(tenant, ["species_equine"])
        assert enabled_species_modules(tenant) == ["species_equine"]
        assert allowed_species_codes(tenant) == {"horse"}

    def test_no_modules_means_no_limits(self):
        tenant = TenantFactory(species_modules=[])
        assert enabled_species_modules(tenant) is None and allowed_species_codes(tenant) is None


class TestSupportToken:
    def call(self, tenant, **kw):
        out = io.StringIO()
        call_command("issue_support_token", email=kw.pop("email", "support@vendor.local"), role="support",
                     tenant=str(tenant.pk), stdout=out, **kw)
        return out.getvalue()

    def test_validation_errors(self, settings):
        tenant = TenantFactory()
        with pytest.raises(CommandError, match="диапазоне"):
            self.call(tenant, hours=100)
        with pytest.raises(CommandError, match="не найден"):
            call_command("issue_support_token", email="s@v.local", role="support", tenant=str(uuid.uuid4()))
        settings.SUPPORT_JWT_SIGNING_KEY = ""
        with pytest.raises(CommandError, match="SUPPORT_JWT_SIGNING_KEY"):
            self.call(tenant)

    def test_existing_service_account_is_moved(self):
        first, second = TenantFactory(), TenantFactory()
        self.call(first)
        self.call(second)
        user = UserFactory._meta.model.objects.get(email="support@vendor.local")
        assert user.tenant == second and user.is_active


def test_unrevoke_clears_cache():
    entry = TokenBlacklist.objects.create(jti=uuid.uuid4(), token_type="user",
                                          expires_at=timezone.now() + timedelta(hours=1))
    assert cache.get(f"{_BLACKLIST_CACHE_PREFIX}{entry.jti}") == "1"
    assert str(entry).startswith("user jti=")
    entry.delete()
    assert cache.get(f"{_BLACKLIST_CACHE_PREFIX}{entry.jti}") is None
