"""
/api/health/ (.full-review T-M3): точные коды ответа, ответ не раскрывает
детали ошибок, медленный брокер не держит воркер gunicorn.
"""
import time

import pytest
from django.core.cache import cache
from rest_framework.test import APIClient

from apps.monitoring.tasks import health as health_tasks
from apps.monitoring.views import HealthCheckView


@pytest.fixture(autouse=True)
def _no_cached_celery_status():
    cache.delete("health:celery")
    yield
    cache.delete("health:celery")


@pytest.mark.django_db
def test_healthy_when_db_redis_and_heartbeat_ok():
    """Доступен без входа (§10.1); при свежем heartbeat — 200 и все проверки ok."""
    health_tasks.heartbeat()
    resp = APIClient().get("/api/health/")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "healthy"
    assert {name: check["status"] for name, check in data["checks"].items()} == {
        "db": "ok", "redis": "ok", "celery": "ok",
    }


@pytest.mark.django_db
def test_celery_down_gives_503_fast_and_hides_exception(monkeypatch):
    """Брокер недоступен: 503 без ожидания и без текста исключения (S-H5)."""
    monkeypatch.setattr("apps.monitoring.tasks.health.heartbeat_age_seconds", lambda: None)

    def broker_down(*args, **kwargs):
        raise ConnectionError("redis://:secret@redis:6379 refused")

    monkeypatch.setattr("config.celery.app.control.inspect", broker_down)
    started = time.monotonic()
    resp = APIClient().get("/api/health/")
    assert time.monotonic() - started < 1.0
    assert resp.status_code == 503
    body = resp.content.decode()
    assert resp.json()["checks"]["celery"] == {"status": "error", "detail": "celery unreachable"}
    assert "secret" not in body and "refused" not in body


@pytest.mark.django_db
def test_celery_result_is_cached_between_requests(monkeypatch):
    """Частые запросы к публичному endpoint не вызывают ping каждый раз (S-H5)."""
    calls = []
    monkeypatch.setattr(HealthCheckView, "_ping_celery", lambda self: calls.append(1) or {"status": "ok"})
    client = APIClient()
    for _ in range(5):
        assert client.get("/api/health/").status_code == 200
    assert len(calls) == 1


@pytest.mark.django_db
def test_db_failure_is_reported_without_details(monkeypatch):
    monkeypatch.setattr(HealthCheckView, "_check_db", lambda self: {"status": "error", "detail": "database unreachable"})
    health_tasks.heartbeat()
    resp = APIClient().get("/api/health/")
    assert resp.status_code == 503
    assert resp.json()["status"] == "unhealthy"
    assert resp.json()["checks"]["db"]["detail"] == "database unreachable"


@pytest.mark.django_db
def test_liveness_is_trivial(client):
    resp = client.get("/api/livez/")
    assert resp.status_code == 200 and resp.json() == {"status": "alive"}


@pytest.mark.django_db
def test_mqtt_broker_checked_only_when_enabled(settings):
    """MQTT_ENABLED: недоступный брокер — 503 без подробностей; иначе ok."""
    import socket

    health_tasks.heartbeat()
    settings.MQTT_ENABLED = True
    settings.MQTT_BROKER_HOST, settings.MQTT_BROKER_PORT = "127.0.0.1", 9  # порт закрыт
    resp = APIClient().get("/api/health/")
    assert resp.status_code == 503
    assert resp.json()["checks"]["mosquitto"] == {"status": "error", "detail": "mqtt broker unreachable"}

    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        settings.MQTT_BROKER_PORT = srv.getsockname()[1]
        resp = APIClient().get("/api/health/")
    assert resp.status_code == 200 and resp.json()["checks"]["mosquitto"] == {"status": "ok"}
