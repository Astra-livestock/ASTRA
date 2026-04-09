import pytest
from rest_framework.test import APIClient

from apps.accounts.permissions import has_perm

from .factories import TenantFactory, UserFactory


@pytest.mark.django_db
class TestRBACMatrix:
    """Тесты RBAC-матрицы (§5.2)."""

    def test_admin_has_all_permissions(self):
        user = UserFactory(role="admin")
        assert has_perm(user, "animal:create") is True
        assert has_perm(user, "vet_action:create") is True
        assert has_perm(user, "user:manage") is True
        assert has_perm(user, "audit_log:view") is True

    def test_vet_permissions(self):
        user = UserFactory(role="vet")
        assert has_perm(user, "vet_action:create") is True
        assert has_perm(user, "vet_action:correct") is True
        assert has_perm(user, "report:export") is True
        assert has_perm(user, "animal:create") is False
        assert has_perm(user, "user:manage") is False

    def test_zootech_permissions(self):
        user = UserFactory(role="zootech")
        assert has_perm(user, "animal:create") is True
        assert has_perm(user, "weighing:create") is True
        assert has_perm(user, "transfer:create") is True
        assert has_perm(user, "vet_action:create") is False
        assert has_perm(user, "user:manage") is False

    def test_viewer_permissions(self):
        user = UserFactory(role="viewer")
        assert has_perm(user, "animal:read") is True
        assert has_perm(user, "report:export") is True
        assert has_perm(user, "animal:create") is False
        assert has_perm(user, "vet_action:create") is False

    def test_support_permissions(self):
        user = UserFactory(role="support")
        assert has_perm(user, "health:view") is True
        assert has_perm(user, "outbox:view") is True
        assert has_perm(user, "animal:read") is False
        assert has_perm(user, "user:manage") is False


@pytest.mark.django_db
class TestUserManagementAPI:
    """Тесты API управления пользователями — только admin."""

    def setup_method(self):
        self.client = APIClient()
        self.tenant = TenantFactory()

    def test_admin_can_list_users(self):
        admin = UserFactory(role="admin", tenant=self.tenant)
        self.client.force_authenticate(user=admin)
        resp = self.client.get("/api/users/")
        assert resp.status_code == 200

    def test_vet_cannot_list_users(self):
        vet = UserFactory(role="vet", tenant=self.tenant)
        self.client.force_authenticate(user=vet)
        resp = self.client.get("/api/users/")
        assert resp.status_code == 403

    def test_admin_can_create_user(self):
        admin = UserFactory(role="admin", tenant=self.tenant)
        self.client.force_authenticate(user=admin)
        resp = self.client.post("/api/users/", {
            "email": "newvet@farm.local",
            "password": "vetpass12345",
            "role": "vet",
            "first_name": "Ветеринар",
        })
        assert resp.status_code == 201
        assert resp.json()["role"] == "vet"

    def test_viewer_cannot_create_user(self):
        viewer = UserFactory(role="viewer", tenant=self.tenant)
        self.client.force_authenticate(user=viewer)
        resp = self.client.post("/api/users/", {
            "email": "hack@farm.local",
            "password": "hackpass12345",
            "role": "admin",
        })
        assert resp.status_code == 403
