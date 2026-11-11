"""API contract tests — матрица ролей × эндпоинтов.

Цель: гарантировать что admin-only API НЕ доступен другим ролям,
И что JSON-схема ответов содержит ожидаемые поля.
"""
from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.accounts.tests.tokens import bearer_token
from apps.cv.tests.factories import ModelVersionFactory
from apps.cv_lab.models import (
    LabDataset,
    LabDatasetItem,
    LabLiveSession,
    LabRun,
    LabSession,
)

pytestmark = pytest.mark.django_db


def _api(user=None):
    c = APIClient()
    if user is not None:
        c.credentials(HTTP_AUTHORIZATION=f"Bearer {bearer_token(user)}")
    return c


@pytest.fixture
def admin_setup():
    t = TenantFactory()
    admin = UserFactory(tenant=t, role="admin")
    sess = LabSession.objects.create(tenant=t, name="contract", created_by=admin)
    ds = LabDataset.objects.create(lab_session=sess, name="d1")
    item = LabDatasetItem.objects.create(dataset=ds, frame_index=0, width=64, height=48)
    mv = ModelVersionFactory()
    run = LabRun.objects.create(
        lab_session=sess, dataset=ds, model_version=mv,
        kind=LabRun.Kind.OFFLINE_DATASET,
    )
    from apps.cameras.tests.factories import CameraDeviceFactory

    cam = CameraDeviceFactory(tenant=t)
    live = LabLiveSession.objects.create(
        lab_session=sess, camera=cam, model_version=mv,
    )
    return {
        "tenant": t,
        "admin": admin,
        "session": sess,
        "dataset": ds,
        "item": item,
        "model_version": mv,
        "run": run,
        "live": live,
    }


# ---------------------------------------------------------------------------
# RBAC matrix: GET и POST на каждый ресурс
# ---------------------------------------------------------------------------
# Владелец хозяйства имеет доступ к лаборатории (cv_lab:* в матрице RBAC)
ROLES_NOT_ADMIN = ["vet", "zootech", "viewer", "accountant", "support"]


class TestRbacMatrix:
    @pytest.mark.parametrize("role", ROLES_NOT_ADMIN)
    @pytest.mark.parametrize("endpoint", [
        "/api/cv/lab/lab-sessions/",
        "/api/cv/lab/datasets/",
        "/api/cv/lab/dataset-items/",
        "/api/cv/lab/annotations/",
        "/api/cv/lab/counting-gt/",
        "/api/cv/lab/runs/",
        "/api/cv/lab/metrics/",
        "/api/cv/lab/live-sessions/",
        "/api/cv/lab/training-jobs/",
        "/api/cv/lab/system/snapshot/",
    ])
    def test_non_admin_role_gets_403_on_get(self, admin_setup, role, endpoint):
        u = UserFactory(tenant=admin_setup["tenant"], role=role)
        c = _api(u)
        r = c.get(endpoint)
        assert r.status_code == 403, f"role={role} endpoint={endpoint} got {r.status_code}"

    @pytest.mark.parametrize("endpoint", [
        "/api/cv/lab/lab-sessions/",
        "/api/cv/lab/datasets/",
        "/api/cv/lab/runs/",
        "/api/cv/lab/live-sessions/",
        "/api/cv/lab/training-jobs/",
    ])
    def test_anon_returns_401(self, endpoint):
        c = _api(None)
        r = c.get(endpoint)
        assert r.status_code == 401

    def test_admin_can_access_all_list_endpoints(self, admin_setup):
        c = _api(admin_setup["admin"])
        for ep in [
            "/api/cv/lab/lab-sessions/",
            "/api/cv/lab/datasets/",
            "/api/cv/lab/dataset-items/",
            "/api/cv/lab/annotations/",
            "/api/cv/lab/counting-gt/",
            "/api/cv/lab/runs/",
            "/api/cv/lab/metrics/",
            "/api/cv/lab/live-sessions/",
            "/api/cv/lab/training-jobs/",
            "/api/cv/lab/system/snapshot/",
        ]:
            r = c.get(ep)
            assert r.status_code == 200, f"endpoint {ep} got {r.status_code}: {r.content[:200]}"


# ---------------------------------------------------------------------------
# Response schema checks
# ---------------------------------------------------------------------------
class TestResponseSchemas:
    def test_lab_session_list_has_pagination(self, admin_setup):
        c = _api(admin_setup["admin"])
        r = c.get("/api/cv/lab/lab-sessions/")
        body = r.json()
        assert "count" in body
        assert "results" in body
        assert isinstance(body["results"], list)

    def test_lab_session_object_has_required_fields(self, admin_setup):
        c = _api(admin_setup["admin"])
        r = c.get(f"/api/cv/lab/lab-sessions/{admin_setup['session'].id}/")
        assert r.status_code == 200
        body = r.json()
        for field in ["id", "tenant", "name", "kind", "status", "created_at", "updated_at"]:
            assert field in body, f"missing field {field}"

    def test_lab_run_progress_returns_dict(self, admin_setup):
        c = _api(admin_setup["admin"])
        r = c.get(f"/api/cv/lab/runs/{admin_setup['run'].id}/progress/")
        assert r.status_code == 200
        body = r.json()
        assert isinstance(body, dict)

    def test_lab_run_metrics_returns_dict(self, admin_setup):
        c = _api(admin_setup["admin"])
        r = c.get(f"/api/cv/lab/runs/{admin_setup['run'].id}/metrics/")
        assert r.status_code == 200
        assert isinstance(r.json(), dict)

    def test_system_snapshot_returns_required_sections(self, admin_setup):
        c = _api(admin_setup["admin"])
        r = c.get("/api/cv/lab/system/snapshot/")
        assert r.status_code == 200
        body = r.json()
        for key in ["cpu", "gpu", "torch", "onnxruntime", "libraries", "model_versions"]:
            assert key in body, f"missing key {key}"


# ---------------------------------------------------------------------------
# Action endpoints: правильные status codes
# ---------------------------------------------------------------------------
class TestActions:
    def test_archive_session(self, admin_setup):
        c = _api(admin_setup["admin"])
        r = c.post(f"/api/cv/lab/lab-sessions/{admin_setup['session'].id}/archive/")
        assert r.status_code == 200
        assert r.json()["status"] == "archived"

    def test_run_start_twice_returns_400(self, admin_setup):
        from apps.cv_lab.models import LabRun

        run = admin_setup["run"]
        run.status = LabRun.Status.RUNNING
        run.save()
        c = _api(admin_setup["admin"])
        r = c.post(f"/api/cv/lab/runs/{run.id}/start/")
        assert r.status_code == 400
