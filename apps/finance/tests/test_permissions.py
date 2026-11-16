"""
RBAC-тесты финансов: viewer/worker не должны видеть finance:read,
zootech не имеет finance:write, owner/accountant имеют полный доступ.
"""
import pytest

from apps.accounts.permissions import user_has_permission
from apps.accounts.tests.factories import TenantFactory, UserFactory


@pytest.mark.django_db
class TestFinancePermissions:
    @pytest.fixture
    def tenant(self):
        return TenantFactory()

    def test_admin_has_finance_write(self, tenant):
        u = UserFactory(tenant=tenant, role="admin")
        assert user_has_permission(u, "finance:write")
        assert user_has_permission(u, "finance:read")

    def test_owner_has_finance_write(self, tenant):
        u = UserFactory(tenant=tenant, role="owner")
        assert user_has_permission(u, "finance:write")

    def test_accountant_has_finance_write(self, tenant):
        u = UserFactory(tenant=tenant, role="accountant")
        assert user_has_permission(u, "finance:write")

    def test_viewer_has_no_finance_read(self, tenant):
        u = UserFactory(tenant=tenant, role="viewer")
        assert not user_has_permission(u, "finance:read")
        assert not user_has_permission(u, "finance:write")

    def test_worker_has_no_finance(self, tenant):
        u = UserFactory(tenant=tenant, role="worker")
        assert not user_has_permission(u, "finance:read")
        assert not user_has_permission(u, "finance:write")

    def test_zootech_no_finance_but_yes_feed(self, tenant):
        u = UserFactory(tenant=tenant, role="zootech")
        assert not user_has_permission(u, "finance:read")
        assert user_has_permission(u, "feed:write")
        assert user_has_permission(u, "ration:write")

    def test_vet_reads_feed_but_no_write(self, tenant):
        u = UserFactory(tenant=tenant, role="vet")
        assert user_has_permission(u, "feed:read")
        assert not user_has_permission(u, "feed:write")

    def test_temp_admin_has_all_permissions(self, tenant):
        u = UserFactory(tenant=tenant, role="temp_admin")
        # У temp_admin RBAC_MATRIX = None — спецхак на полный доступ.
        assert user_has_permission(u, "finance:write")
        assert user_has_permission(u, "feed:write")
        assert user_has_permission(u, "cis:export")

    def test_support_has_no_finance(self, tenant):
        u = UserFactory(tenant=tenant, role="support")
        assert not user_has_permission(u, "finance:read")
