import pytest
from rest_framework.test import APIClient

from apps.accounts.permissions import user_has_permission as has_perm

from .factories import TenantFactory, UserFactory


@pytest.mark.django_db
class TestRBACMatrix:
    """Тесты RBAC-матрицы (§5.2)."""

    def test_admin_has_all_permissions(self):
        user = UserFactory(role="admin")
        assert has_perm(user, "animal:write") is True
        assert has_perm(user, "vet:write") is True
        assert has_perm(user, "user:manage") is True
        assert has_perm(user, "audit:read") is True

    def test_vet_permissions(self):
        user = UserFactory(role="vet")
        assert has_perm(user, "vet:write") is True
        assert has_perm(user, "vet:correct") is True
        assert has_perm(user, "report:export") is True
        assert has_perm(user, "animal:write") is False
        assert has_perm(user, "user:manage") is False

    def test_zootech_permissions(self):
        user = UserFactory(role="zootech")
        assert has_perm(user, "animal:write") is True
        assert has_perm(user, "weighing:write") is True
        assert has_perm(user, "transfer:write") is True
        assert has_perm(user, "vet:write") is False
        assert has_perm(user, "user:manage") is False

    def test_viewer_permissions(self):
        user = UserFactory(role="viewer")
        assert has_perm(user, "animal:read") is True
        assert has_perm(user, "report:export") is True
        assert has_perm(user, "animal:write") is False
        assert has_perm(user, "vet:write") is False

    def test_support_permissions(self):
        user = UserFactory(role="support")
        assert has_perm(user, "health:read") is True
        assert has_perm(user, "outbox:read") is True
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
        colleague = UserFactory(role="vet", tenant=self.tenant)
        UserFactory(role="vet")  # другое хозяйство — не видно
        self.client.force_authenticate(user=admin)
        resp = self.client.get("/api/users/")
        assert resp.status_code == 200
        body = resp.json()
        rows = body["results"] if isinstance(body, dict) else body
        assert {u["email"] for u in rows} == {admin.email, colleague.email}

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
        from apps.accounts.models import User

        created = User.objects.get(email="newvet@farm.local")
        assert created.tenant_id == self.tenant.id and created.check_password("vetpass12345")
        assert "password" not in resp.json()

    def test_viewer_cannot_create_user(self):
        viewer = UserFactory(role="viewer", tenant=self.tenant)
        self.client.force_authenticate(user=viewer)
        resp = self.client.post("/api/users/", {
            "email": "hack@farm.local",
            "password": "hackpass12345",
            "role": "admin",
        })
        assert resp.status_code == 403
        from apps.accounts.models import User

        assert not User.objects.filter(email="hack@farm.local").exists()
