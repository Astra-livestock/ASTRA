"""Smoke-тесты HTML-страниц: рендерятся, содержат ключевые элементы."""
from __future__ import annotations

import pytest

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cv.tests.factories import ModelVersionFactory
from apps.cv_lab.models import (
    LabDataset,
    LabDatasetItem,
    LabRun,
    LabSession,
)

pytestmark = [pytest.mark.django_db, pytest.mark.smoke]


def _admin(client, role="admin"):
    t = TenantFactory()
    u = UserFactory(tenant=t, role=role)
    client.force_login(u)
    return t, u


class TestLabHome:
    def test_renders_with_stat_cards(self, client):
        _admin(client)
        r = client.get("/cv/lab/")
        assert r.status_code == 200
        body = r.content.decode("utf-8")
        # Stat-cards рендерятся
        assert "stat-card" in body
        # Sidebar блок виден
        assert "Лаборатория CV" in body or "/cv/lab/" in body


class TestLabHomeEnvironment:
    """Карточка окружения + alert о контейнере (фикс бага hardware detection)."""

    _FAKE_SNAP = {
        "schema_version": 2,
        "collected_at": "2026-05-29T00:00:00+00:00",
        "source": "live",
        "environment": {
            "os": "Linux", "os_release": "6.6-microsoft-standard-WSL2",
            "architecture": "x86_64", "python_version": "3.12.13",
            "python_implementation": "CPython", "in_container": True,
            "container_indicators": ["dockerenv"], "is_wsl": True,
            "note": "Показатели CPU/RAM/GPU относятся к контейнеру (виртуальная машина WSL2).",
        },
        "cpu": {"cpu_percent": 1.0, "ram_percent": 10.0, "ram_used_mb": 1000, "ram_total_mb": 16000},
        "gpu": {"available": False, "status": "no_library", "reason": "нет библиотеки"},
        "torch": {"installed": True, "version": "2.5.1+cpu", "build": "cpu",
                  "cuda_available": False, "cuda_build": None, "device_recommended": "cpu",
                  "note": "PyTorch установлен в CPU-сборке (+cpu)."},
        "onnxruntime": {"installed": True, "version": "1.19.2", "providers": ["CPUExecutionProvider"]},
        "libraries": {"numpy": "2.2.0", "opencv": "4.10.0"},
        "model_versions": {"total": 0, "by_status": {}, "by_task": {}, "baseline_count": 0},
    }

    def test_home_shows_container_alert_and_env(self, client, monkeypatch):
        from apps.cv_lab import web_views

        monkeypatch.setattr(web_views, "get_system_snapshot", lambda: self._FAKE_SNAP)
        _admin(client)
        r = client.get("/cv/lab/")
        assert r.status_code == 200
        body = r.content.decode("utf-8")
        assert "в контейнере" in body           # бейдж/alert
        assert "WSL2" in body
        assert "Python 3.12.13" in body
        assert "Обновлено:" in body             # timestamp в футере карточки
        assert "CPU-сборке" in body             # honest torch note


class TestRunDetailPlotly:
    def test_dashboard_contains_plotly_containers(self, client):
        t, u = _admin(client)
        sess = LabSession.objects.create(tenant=t, name="x", created_by=u)
        ds = LabDataset.objects.create(lab_session=sess, name="x")
        mv = ModelVersionFactory()
        run = LabRun.objects.create(lab_session=sess, dataset=ds, model_version=mv)
        r = client.get(f"/cv/lab/runs/{run.id}/")
        assert r.status_code == 200
        body = r.content.decode("utf-8")
        for chart_id in ['id="prChart"', 'id="rocChart"', 'id="cmChart"', 'id="confChart"', 'id="latencyChart"']:
            assert chart_id in body, f"missing {chart_id}"
        # Plotly загружен
        assert "plotly.min.js" in body


class TestAnnotatorKonva:
    def test_annotator_includes_konva_and_script(self, client):
        t, u = _admin(client)
        sess = LabSession.objects.create(tenant=t, name="x", created_by=u)
        ds = LabDataset.objects.create(
            lab_session=sess, name="x", classes_json=[{"id": 0, "name": "sheep"}]
        )
        item = LabDatasetItem.objects.create(dataset=ds, frame_index=0, width=64, height=48)
        r = client.get(f"/cv/lab/datasets/{ds.id}/annotator/{item.id}/")
        assert r.status_code == 200
        body = r.content.decode("utf-8")
        assert "konva.min.js" in body
        assert "annotator.js" in body


class TestSidebarRoleBased:
    def test_admin_sees_cv_lab_link(self, client):
        _admin(client, role="admin")
        r = client.get("/cv/lab/")
        body = r.content.decode("utf-8")
        # ссылка на cv_lab:home в sidebar блоке
        assert "Лаборатория CV" in body

    def test_vet_does_not_see_cv_lab(self, client):
        t = TenantFactory()
        u = UserFactory(tenant=t, role="vet")
        client.force_login(u)
        # vet → 403 на /cv/lab/ — это главная защита
        r = client.get("/cv/lab/")
        assert r.status_code == 403
        # API admin-only тоже отдаёт 403
        from rest_framework.test import APIClient

        from apps.accounts.tests.tokens import bearer_token

        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {bearer_token(u)}")
        r2 = api.get("/api/cv/lab/lab-sessions/")
        assert r2.status_code == 403
