import pytest
from rest_framework.test import APIClient


@pytest.mark.django_db
class TestHealthCheck:
    def setup_method(self):
        self.client = APIClient()

    def test_health_endpoint_accessible(self):
        """Health check доступен без аутентификации (§10.1)."""
        resp = self.client.get("/api/health/")
        # В тестовом окружении Redis/Celery могут быть недоступны
        assert resp.status_code in (200, 503)
        data = resp.json()
        assert "status" in data
        assert "checks" in data
        assert "db" in data["checks"]

    def test_health_db_check(self):
        """PostgreSQL check должен пройти (тестовая БД доступна)."""
        resp = self.client.get("/api/health/")
        data = resp.json()
        assert data["checks"]["db"]["status"] == "ok"
