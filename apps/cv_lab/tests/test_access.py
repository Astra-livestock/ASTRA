"""Тесты доступа: admin/temp_admin видят /cv/lab/*, остальные — 403/404.

Раздел изолирован от обычных пользователей: ни web-UI, ни API не должны
отдавать данные ролям vet/zootech/viewer/accountant/support.
"""
from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.accounts.tests.tokens import bearer_token
from apps.cv_lab.models import LabSession

pytestmark = pytest.mark.django_db


def _api(user):
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {bearer_token(user)}")
    return c


def _web(user, client):
    client.force_login(user)
    return client


class TestApiAccess:
    def test_admin_can_create_and_list(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        c = _api(u)

        r = c.post(
            "/api/cv/lab/lab-sessions/",
            {"name": "Eval YOLO v1", "kind": "offline_video", "status": "draft"},
            format="json",
        )
        assert r.status_code == 201, r.content
        assert r.json()["name"] == "Eval YOLO v1"
        assert r.json()["kind"] == "offline_video"

        r = c.get("/api/cv/lab/lab-sessions/")
        assert r.status_code == 200
        assert r.json()["count"] == 1

    def test_temp_admin_has_access(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="temp_admin")
        c = _api(u)
        r = c.get("/api/cv/lab/lab-sessions/")
        assert r.status_code == 200

    @pytest.mark.parametrize("role", ["vet", "zootech", "viewer", "accountant", "support"])
    def test_non_admin_roles_get_403(self, role):
        t = TenantFactory()
        u = UserFactory(tenant=t, role=role)
        c = _api(u)
        r = c.get("/api/cv/lab/lab-sessions/")
        assert r.status_code == 403, f"role={role} got {r.status_code}"

        r = c.post(
            "/api/cv/lab/lab-sessions/",
            {"name": "x", "kind": "offline_video"},
            format="json",
        )
        assert r.status_code == 403, f"role={role} got {r.status_code} on POST"

    def test_other_tenant_cannot_see_session(self):
        t1 = TenantFactory()
        t2 = TenantFactory()
        u1 = UserFactory(tenant=t1, role="admin")
        u2 = UserFactory(tenant=t2, role="admin")
        sess = LabSession.objects.create(tenant=t1, name="t1-only", created_by=u1)

        c2 = _api(u2)
        r = c2.get(f"/api/cv/lab/lab-sessions/{sess.id}/")
        assert r.status_code == 404, r.content

        r = c2.get("/api/cv/lab/lab-sessions/")
        assert r.status_code == 200
        assert r.json()["count"] == 0

    def test_system_snapshot_admin_only(self):
        t = TenantFactory()
        admin = UserFactory(tenant=t, role="admin")
        viewer = UserFactory(tenant=t, role="viewer")

        r = _api(admin).get("/api/cv/lab/system/snapshot/")
        assert r.status_code == 200
        body = r.json()
        # Базовые ключи должны быть
        assert "cpu" in body and "gpu" in body
        assert "libraries" in body
        assert "model_versions" in body

        r = _api(viewer).get("/api/cv/lab/system/snapshot/")
        assert r.status_code == 403

    def test_system_snapshot_has_environment_and_no_store(self):
        t = TenantFactory()
        admin = UserFactory(tenant=t, role="admin")
        r = _api(admin).get("/api/cv/lab/system/snapshot/")
        assert r.status_code == 200
        body = r.json()
        # Новые поля диагностики окружения (фикс бага с железом после переноса ПК)
        assert "environment" in body
        assert body["source"] == "live"
        assert "collected_at" in body
        assert "in_container" in body["environment"]
        # never_cache: промежуточные кэши (браузер/прокси) не должны хранить ответ
        assert "no-store" in r.get("Cache-Control", "")

    def test_archive_action(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        s = LabSession.objects.create(tenant=t, name="x", created_by=u)
        c = _api(u)
        r = c.post(f"/api/cv/lab/lab-sessions/{s.id}/archive/")
        assert r.status_code == 200
        s.refresh_from_db()
        assert s.status == "archived"


class TestWebAccess:
    def test_admin_can_open_home(self, client):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        client.force_login(u)
        r = client.get("/cv/lab/")
        assert r.status_code == 200
        assert b"\xd0\x9b\xd0\xb0\xd0\xb1\xd0\xbe\xd1\x80\xd0\xb0\xd1\x82\xd0\xbe\xd1\x80\xd0\xb8\xd1\x8f" in r.content  # «Лаборатория»

    @pytest.mark.parametrize("cpu, expected", [
        ({"ram_used_mb": 9123.4, "ram_total_mb": 16000.0, "ram_percent": 57}, "9 123 / 16 000 MB"),
        ({}, ""),
    ])
    def test_ram_caption(self, client, cpu, expected):
        """Подпись RAM: раньше цепочка |add в шаблоне выводила « MB» без чисел."""
        from unittest import mock

        client.force_login(UserFactory(tenant=TenantFactory(), role="admin"))
        snapshot = {"cpu": cpu, "gpu": {"available": False}, "model_versions": {"total": 0, "baseline_count": 0},
                    "environment": {"in_container": False}}
        with mock.patch("apps.cv_lab.web_views.get_system_snapshot", return_value=snapshot):
            r = client.get("/cv/lab/")
        assert r.context["ram_text"] == expected

    @pytest.mark.parametrize("role", ["vet", "viewer", "zootech", "accountant", "support"])
    def test_non_admin_gets_403(self, client, role):
        t = TenantFactory()
        u = UserFactory(tenant=t, role=role)
        client.force_login(u)
        r = client.get("/cv/lab/")
        assert r.status_code == 403, f"role={role}"

        r = client.get("/cv/lab/sessions/")
        assert r.status_code == 403, f"role={role} on list"

    def test_anonymous_redirected_to_login(self, client):
        r = client.get("/cv/lab/")
        # permission_required → redirect_to_login
        assert r.status_code in (302, 301)

    def test_session_detail_other_tenant_404(self, client):
        t1 = TenantFactory()
        t2 = TenantFactory()
        u1 = UserFactory(tenant=t1, role="admin")
        u2 = UserFactory(tenant=t2, role="admin")
        s = LabSession.objects.create(tenant=t1, name="t1", created_by=u1)
        client.force_login(u2)
        r = client.get(f"/cv/lab/sessions/{s.id}/")
        assert r.status_code == 404


class TestAuditLog:
    def test_create_writes_audit(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        c = _api(u)
        c.post(
            "/api/cv/lab/lab-sessions/",
            {"name": "audited", "kind": "offline_video"},
            format="json",
        )
        from apps.cv_lab.models import LabAuditLog

        logs = LabAuditLog.objects.filter(action="lab_session.create")
        assert logs.count() == 1
        assert logs.first().user_id == u.id

    def test_audit_is_immutable(self):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="admin")
        from apps.cv_lab.services.audit import record_audit

        log = record_audit(lab_session=None, user=u, action="test.action", payload={"x": 1})
        with pytest.raises(ValueError, match="immutable"):
            log.action = "modified"
            log.save()
        with pytest.raises(ValueError, match="immutable"):
            log.delete()
