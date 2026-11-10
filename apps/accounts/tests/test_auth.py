import pytest
from rest_framework.test import APIClient

from .factories import TenantFactory, UserFactory


@pytest.mark.django_db
class TestAuthEndpoints:
    def setup_method(self):
        self.client = APIClient()
        self.tenant = TenantFactory()
        self.user = UserFactory(
            email="auth@farm.local",
            tenant=self.tenant,
            role="admin",
        )

    def test_login_success(self):
        resp = self.client.post("/api/auth/login/", {
            "email": "auth@farm.local",
            "password": "testpass1234",
        })
        assert resp.status_code == 200
        data = resp.json()
        assert "access" in data
        assert "refresh" in data
        assert data["user"]["email"] == "auth@farm.local"

    def test_login_wrong_password(self):
        resp = self.client.post("/api/auth/login/", {
            "email": "auth@farm.local",
            "password": "wrongpassword",
        })
        assert resp.status_code == 400

    def test_login_inactive_user(self):
        self.user.is_active = False
        self.user.save()
        resp = self.client.post("/api/auth/login/", {
            "email": "auth@farm.local",
            "password": "testpass1234",
        })
        assert resp.status_code == 400

    def test_me_authenticated(self):
        self.client.force_authenticate(user=self.user)
        resp = self.client.get("/api/auth/me/")
        assert resp.status_code == 200
        assert resp.json()["email"] == "auth@farm.local"

    def test_me_unauthenticated(self):
        resp = self.client.get("/api/auth/me/")
        assert resp.status_code == 401

    def test_logout(self):
        login_resp = self.client.post("/api/auth/login/", {
            "email": "auth@farm.local",
            "password": "testpass1234",
        })
        refresh = login_resp.json()["refresh"]
        access = login_resp.json()["access"]

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        resp = self.client.post("/api/auth/logout/", {"refresh": refresh})
        assert resp.status_code == 205
        # refresh после выхода больше не выдаёт новых токенов (T-M5)
        self.client.credentials()
        assert self.client.post("/api/auth/refresh/", {"refresh": refresh}).status_code == 401

    def test_token_refresh(self):
        login_resp = self.client.post("/api/auth/login/", {
            "email": "auth@farm.local",
            "password": "testpass1234",
        })
        refresh = login_resp.json()["refresh"]

        resp = self.client.post("/api/auth/refresh/", {"refresh": refresh})
        assert resp.status_code == 200
        assert "access" in resp.json()
