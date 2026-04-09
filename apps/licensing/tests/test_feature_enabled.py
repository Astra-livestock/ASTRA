from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.tests.factories import TenantFactory
from apps.licensing.models import License
from apps.licensing.services import feature_enabled, get_enabled_features


@pytest.mark.django_db
class TestFeatureEnabled:
    """Двухуровневый feature-gating (§3.1)."""

    def setup_method(self):
        self.tenant = TenantFactory(
            species_modules=["species_mrs", "species_cattle_dairy"],
        )
        self.license = License.objects.create(
            tenant=self.tenant,
            key="test-license-key-001",
            features=["core", "species_mrs", "iot"],
            tier="professional",
            expires_at=timezone.now() + timedelta(days=365),
        )

    def test_feature_in_both_license_and_tenant(self):
        """species_mrs есть в License.features И Tenant.species_modules → True."""
        assert feature_enabled(self.tenant, "species_mrs") is True

    def test_feature_in_license_not_in_tenant(self):
        """iot есть в License.features, но НЕ в Tenant.species_modules → False."""
        assert feature_enabled(self.tenant, "iot") is False

    def test_feature_in_tenant_not_in_license(self):
        """species_cattle_dairy в Tenant.species_modules, но НЕ в License.features → False."""
        assert feature_enabled(self.tenant, "species_cattle_dairy") is False

    def test_feature_not_in_either(self):
        """species_equine нет нигде → False."""
        assert feature_enabled(self.tenant, "species_equine") is False

    def test_expired_license(self):
        """Истёкшая лицензия → False для всего."""
        self.license.expires_at = timezone.now() - timedelta(days=1)
        self.license.save()
        assert feature_enabled(self.tenant, "species_mrs") is False

    def test_inactive_license(self):
        """Деактивированная лицензия → False."""
        self.license.is_active = False
        self.license.save()
        assert feature_enabled(self.tenant, "species_mrs") is False

    def test_no_license(self):
        """Нет лицензии → False."""
        tenant_no_lic = TenantFactory(species_modules=["species_mrs"])
        assert feature_enabled(tenant_no_lic, "species_mrs") is False


@pytest.mark.django_db
class TestGetEnabledFeatures:
    def test_returns_intersection(self):
        tenant = TenantFactory(species_modules=["species_mrs", "species_cattle_dairy"])
        License.objects.create(
            tenant=tenant,
            key="test-key-002",
            features=["core", "species_mrs", "iot"],
            tier="professional",
            expires_at=timezone.now() + timedelta(days=365),
        )
        result = get_enabled_features(tenant)
        assert result == ["species_mrs"]

    def test_no_license_returns_empty(self):
        tenant = TenantFactory()
        assert get_enabled_features(tenant) == []
