"""Мониторинг и оповещения (.full-review OPS-H4)."""
import os
import time
from collections import namedtuple

import pytest
from django.core.cache import cache
from django.test import override_settings

from apps.accounts.tests.factories import UserFactory
from apps.monitoring.tasks import health


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()
    yield
    cache.clear()


def test_disk_check(monkeypatch, tmp_path):
    usage = namedtuple("u", "total used free")
    monkeypatch.setattr(health.shutil, "disk_usage", lambda p: usage(100, 95, 5))
    assert "Мало места" in health.check_disk(str(tmp_path), 15)
    monkeypatch.setattr(health.shutil, "disk_usage", lambda p: usage(100, 50, 50))
    assert health.check_disk(str(tmp_path), 15) is None


def test_backup_freshness(tmp_path):
    assert "Нет ни одного" in health.check_backup_freshness(str(tmp_path), 30)
    dump = tmp_path / "farmdb_1.dump"
    dump.write_bytes(b"x")
    assert health.check_backup_freshness(str(tmp_path), 30) is None
    os.utime(dump, (time.time() - 40 * 3600,) * 2)
    assert "40 ч" in health.check_backup_freshness(str(tmp_path), 30)


def test_heartbeat_roundtrip():
    assert health.check_heartbeat() is not None
    health.heartbeat()
    assert health.check_heartbeat() is None


@pytest.mark.django_db
def test_wal_check_runs_on_postgres():
    # В тестовой БД archive_mode=off — проверка не тревожит, но SQL выполняется
    assert health.check_wal_archiver() is None


@pytest.mark.django_db
def test_alerts_admins_once_per_day(monkeypatch, tmp_path):
    from apps.notifications.models import Notification

    admin = UserFactory(role="admin")
    monkeypatch.setattr(health, "collect_problems", lambda: {"backup_age": "Бэкап устарел"})
    health.system_health_check()
    health.system_health_check()
    assert Notification.objects.filter(user=admin, title="Проблема сервера АСТРА").count() == 1

    monkeypatch.setattr(health, "collect_problems", lambda: {})
    health.system_health_check()  # проблема ушла
    monkeypatch.setattr(health, "collect_problems", lambda: {"backup_age": "Бэкап устарел"})
    health.system_health_check()  # вернулась — уведомляем снова
    assert Notification.objects.filter(user=admin, title="Проблема сервера АСТРА").count() == 2


@pytest.mark.django_db
def test_one_broken_check_does_not_hide_others(monkeypatch):
    monkeypatch.setattr(health, "check_heartbeat", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    with override_settings(BACKUP_DIR="/nonexistent-dir"):
        problems = health.collect_problems()
    assert "heartbeat" in problems and "backup_age" in problems


def test_health_endpoint_prefers_heartbeat(client, monkeypatch):
    from apps.monitoring.views import HealthCheckView

    health.heartbeat()

    def no_ping(*a, **k):
        raise AssertionError("inspect().ping не должен вызываться при свежем heartbeat")

    monkeypatch.setattr("config.celery.app.control.inspect", no_ping)
    assert HealthCheckView()._ping_celery()["status"] == "ok"


@pytest.mark.django_db
def test_retention_removes_only_old_finished_records():
    from datetime import timedelta

    from django.utils import timezone

    from apps.integration.models import OutboxEvent, SyncLog
    from apps.monitoring.tasks.retention import cleanup_old_records

    user = UserFactory(role="admin")
    old = timezone.now() - timedelta(days=400)
    sent = OutboxEvent.objects.create(event_type="x", payload={}, tenant=user.tenant, status="sent")
    dead = OutboxEvent.objects.create(event_type="x", payload={}, tenant=user.tenant, status="dead_letter")
    log = SyncLog.objects.create(direction="outbound", system="herriot", status="ok", tenant=user.tenant)
    OutboxEvent.objects.filter(pk__in=[sent.pk, dead.pk]).update(created_at=old)
    SyncLog.objects.filter(pk=log.pk).update(created_at=old)

    removed = cleanup_old_records()
    assert removed["outbox"] == 1 and removed["sync_logs"] == 1
    assert OutboxEvent.objects.filter(pk=dead.pk).exists()  # проблемные не трогаем
