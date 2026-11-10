import pytest
from rest_framework.test import APIClient

from .factories import TenantFactory, UserFactory


@pytest.mark.django_db
class TestTenantMiddleware:
    def setup_method(self):
        self.client = APIClient()

    def test_health_exempt_from_tenant(self):
        """Health check доступен без аутентификации и без tenant."""
        from apps.monitoring.tasks.health import heartbeat

        heartbeat()  # свежий heartbeat — проверка Celery без inspect().ping()
        resp = self.client.get("/api/health/")
        assert resp.status_code == 200
        assert resp.json()["status"] == "healthy"

    def test_maintenance_mode_blocks_writes(self):
        """Maintenance mode — POST/PUT/PATCH/DELETE возвращают 503 (§9.2)."""
        tenant = TenantFactory(maintenance_mode=True)
        user = UserFactory(role="admin", tenant=tenant)
        self.client.force_authenticate(user=user)

        resp = self.client.post("/api/users/", {
            "email": "new@farm.local",
            "password": "pass1234567",
            "role": "viewer",
        })
        assert resp.status_code == 503

    def test_maintenance_mode_allows_reads(self):
        """Maintenance mode — GET запросы проходят."""
        tenant = TenantFactory(maintenance_mode=True)
        user = UserFactory(role="admin", tenant=tenant)
        self.client.force_authenticate(user=user)

        resp = self.client.get("/api/users/")
        assert resp.status_code == 200

    def test_normal_mode_allows_writes(self):
        """Без maintenance — POST проходит."""
        tenant = TenantFactory(maintenance_mode=False)
        user = UserFactory(role="admin", tenant=tenant)
        self.client.force_authenticate(user=user)

        resp = self.client.post("/api/users/", {
            "email": "new2@farm.local",
            "password": "pass12345678",
            "role": "viewer",
        })
        assert resp.status_code == 201
