"""
Мониторинг, оставшиеся ветки: проверки небезопасных настроек, ошибки
бэкапа (шифрование, таймаут, пустая media), базовая копия pg_basebackup,
проверки WAL/ВетИС/TLS и проверка здоровья сервисов (кэш, Celery, S3).
"""
import io
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core.management import call_command
from django.db import DatabaseError
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.integration.tests.factories import OutboxEventFactory
from apps.monitoring import checks
from apps.monitoring.tasks import backup, basebackup, health
from apps.monitoring.views import HealthCheckView


def proc(returncode=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class TestChecks:
    def test_redis_and_mqtt_defaults(self, settings):
        settings.CELERY_BROKER_URL = "redis://:astra_redis_password@redis:6379/0"
        settings.MQTT_ENABLED, settings.MQTT_PASSWORD = True, "astra_mqtt_password"
        with mock.patch("apps.accounts.models.User.objects.filter", side_effect=DatabaseError("no table")):
            problems = checks.insecure_defaults()
        assert any("Redis" in p for p in problems) and any("MQTT" in p for p in problems)

    def test_debug_skips_deploy_checks(self, settings):
        settings.DEBUG = True
        assert checks.insecure_defaults_check(None) == [] and checks.dev_settings_check(None) == []
        assert health.check_insecure_defaults() is None


class TestBackupFailures:
    def test_encryption_failure(self, tmp_path, settings):
        settings.BACKUP_PASSPHRASE = "secret"
        dump = tmp_path / "farmdb_1.dump"
        dump.write_bytes(b"x")
        with mock.patch.object(subprocess, "run", return_value=proc(1, stderr="bad cipher")), \
                pytest.raises(backup.BackupError):
            backup.encrypt_if_configured(dump)
        assert dump.exists() and not list(tmp_path.glob("*.tmp"))

    def test_dump_timeout_and_missing_media(self, tmp_path, settings):
        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("pg_dump", 1800)), \
                pytest.raises(backup.BackupError):
            backup.dump_database(str(tmp_path), "t")
        settings.MEDIA_ROOT = str(tmp_path / "absent")
        assert backup.archive_media(str(tmp_path), "t") is None

    def test_media_archive_failure_removes_temp(self, tmp_path, settings):
        settings.MEDIA_ROOT = str(tmp_path / "media")
        (tmp_path / "media").mkdir()
        with mock.patch("tarfile.open", side_effect=OSError("disk full")) as tar_open, pytest.raises(OSError):
            (tmp_path / "media_t.tar.gz.tmp").write_bytes(b"partial")
            backup.archive_media(str(tmp_path), "t")
        assert tar_open.called and not (tmp_path / "media_t.tar.gz.tmp").exists()

    def test_cleanup_ignores_foreign_files(self, tmp_path):
        (tmp_path / "notes.txt").write_text("keep")
        assert backup.cleanup_old_backups(str(tmp_path), 0) == 0

    @pytest.mark.django_db
    def test_notify_failure_is_logged(self):
        UserFactory(role="admin")
        with mock.patch("apps.notifications.services.create_notification", side_effect=RuntimeError("smtp")):
            backup.notify_backup_failure("disk full")

    def test_daily_backup_success_and_retry(self, tmp_path, settings):
        settings.BACKUP_DIR = str(tmp_path)
        dump = tmp_path / "farmdb_x.dump"
        dump.write_bytes(b"PGDMP")
        with mock.patch.object(backup, "dump_database", return_value=dump), \
                mock.patch.object(backup, "archive_media", return_value=None):
            result = backup.daily_backup.run()
        assert result["file"] == str(dump) and result["media"] is None
        with mock.patch.object(backup, "dump_database", side_effect=OSError("full")), \
                mock.patch.object(backup.daily_backup, "retry", side_effect=RuntimeError("retry")), \
                pytest.raises(RuntimeError, match="retry"):
            backup.daily_backup.run()

    def test_backup_now_with_media(self, tmp_path, settings):
        settings.BACKUP_DIR = str(tmp_path)
        dump, media = tmp_path / "farmdb.dump", tmp_path / "media.tar.gz"
        dump.write_bytes(b"1")
        media.write_bytes(b"22")
        out = io.StringIO()
        with mock.patch("apps.monitoring.management.commands.backup_now.dump_database", return_value=dump), \
                mock.patch("apps.monitoring.management.commands.backup_now.archive_media", return_value=media):
            call_command("backup_now", stdout=out)
        assert "Файлы:" in out.getvalue()


class TestBaseBackup:
    def fake_basebackup(self, manifest=None, stderr="", make_tar=True, returncode=0):
        def run(cmd, **kwargs):
            tmp = basebackup.Path(cmd[cmd.index("-D") + 1])
            tmp.mkdir(parents=True, exist_ok=True)
            if make_tar:
                (tmp / "base.tar.gz").write_bytes(b"tar")
            if manifest is not None:
                (tmp / "backup_manifest").write_text(json.dumps(manifest))
            return proc(returncode, stderr=stderr)
        return run

    def test_manifest_and_stderr_start_point(self, tmp_path, settings):
        settings.BACKUP_PASSPHRASE = ""
        manifest = {"WAL-Ranges": [{"Start-LSN": "0/3000028", "Timeline": 1}]}
        with mock.patch.object(subprocess, "run", side_effect=self.fake_basebackup(manifest)):
            target = basebackup.take_base_backup(str(tmp_path), "a")
        assert (target / "START_WAL").read_text() == "000000010000000000000003"
        stderr = "pg_basebackup: write-ahead log start point: 0/5000060 on timeline 2"
        with mock.patch.object(subprocess, "run", side_effect=self.fake_basebackup(stderr=stderr)):
            target = basebackup.take_base_backup(str(tmp_path), "b")
        assert (target / "START_WAL").read_text() == "000000020000000000000005"

    @pytest.mark.parametrize("kwargs", [{"returncode": 1}, {"make_tar": False, "manifest": {"WAL-Ranges": []}}])
    def test_failures_leave_nothing(self, tmp_path, kwargs):
        with mock.patch.object(subprocess, "run", side_effect=self.fake_basebackup(**kwargs)), \
                pytest.raises(backup.BackupError):
            basebackup.take_base_backup(str(tmp_path), "c")
        assert list(tmp_path.iterdir()) == []

    def test_retention_without_marker(self, tmp_path):
        (tmp_path / "base_1").mkdir()
        assert basebackup.apply_retention(str(tmp_path), 2) is None

    def test_weekly_task(self, tmp_path, settings):
        settings.BACKUP_DIR = str(tmp_path)
        target = tmp_path / "base_x"
        with mock.patch.object(basebackup, "take_base_backup", return_value=target), \
                mock.patch.object(basebackup, "apply_retention", return_value="WAL1"):
            assert basebackup.weekly_base_backup.run() == {"path": str(target), "wal_keep_from": "WAL1"}
        task = basebackup.weekly_base_backup
        with mock.patch.object(basebackup, "take_base_backup", side_effect=backup.BackupError("x")), \
                mock.patch.object(task, "retry", side_effect=RuntimeError("retry")), \
                pytest.raises(RuntimeError, match="retry"):
            task.run()
        task.push_request(retries=task.max_retries)
        try:
            with mock.patch.object(basebackup, "take_base_backup", side_effect=OSError("x")),                     mock.patch.object(basebackup, "notify_backup_failure") as notify, pytest.raises(OSError):
                task.run()
        finally:
            task.pop_request()
        notify.assert_called_once()


class TestHealthChecks:
    @pytest.mark.django_db
    def test_wal_archiver_states(self):
        cursor = mock.MagicMock()
        cursor.__enter__.return_value = cursor
        now = timezone.now()
        cursor.fetchone.side_effect = [(5, 2, now - timedelta(hours=1), now), ("on",)]
        with mock.patch.object(health, "connection", SimpleNamespace(vendor="postgresql", cursor=lambda: cursor)):
            assert "WAL" in health.check_wal_archiver()
        with mock.patch.object(health, "connection", SimpleNamespace(vendor="sqlite")):
            assert health.check_wal_archiver() is None

    @pytest.mark.django_db
    def test_vetis_backlog(self, settings):
        settings.HERRIOT_ENABLED = True
        event = OutboxEventFactory(status="pending")
        type(event).objects.filter(pk=event.pk).update(created_at=timezone.now() - timedelta(days=3))
        assert "ВетИС" in health.check_vetis_backlog()
        type(event).objects.filter(pk=event.pk).update(status="sent")
        assert health.check_vetis_backlog() is None

    def test_tls_certificate(self):
        assert health.check_tls_certificate("") is None
        with mock.patch("ssl.get_server_certificate", side_effect=OSError("refused")):
            assert health.check_tls_certificate("nginx") is None
        soon = (datetime.now(UTC) + timedelta(days=5)).strftime("%b %d %H:%M:%S %Y GMT")
        later = (datetime.now(UTC) + timedelta(days=300)).strftime("%b %d %H:%M:%S %Y GMT")
        with mock.patch("ssl.get_server_certificate", return_value="PEM"):
            with mock.patch.object(subprocess, "run", return_value=proc(stdout=f"notAfter={soon}")):
                assert "истекает" in health.check_tls_certificate("nginx")
            with mock.patch.object(subprocess, "run", return_value=proc(stdout=f"notAfter={later}")):
                assert health.check_tls_certificate("nginx") is None
            with mock.patch.object(subprocess, "run", return_value=proc(1)):
                assert health.check_tls_certificate("nginx") is None


class TestHealthView:
    def view(self):
        return HealthCheckView()

    def test_cache_failures(self):
        with mock.patch("apps.monitoring.views.cache") as cache:
            cache.get.return_value = "stale"
            assert self.view()._check_redis()["detail"] == "cache read/write failed"
            cache.set.side_effect = ConnectionError("down")
            assert self.view()._check_redis()["detail"] == "cache unreachable"

    def test_celery_ping_and_cache_write_failure(self):
        with mock.patch("apps.monitoring.tasks.health.heartbeat_age_seconds", return_value=None), \
                mock.patch("config.celery.app.control.inspect") as inspect:
            inspect.return_value.ping.return_value = {"w1": "pong"}
            assert self.view()._ping_celery() == {"status": "ok", "workers": 1}
            inspect.return_value.ping.return_value = None
            assert self.view()._ping_celery()["status"] == "warning"
        with mock.patch("apps.monitoring.views.cache") as cache:
            cache.get.return_value = None
            cache.set.side_effect = ConnectionError("down")
            with mock.patch.object(HealthCheckView, "_ping_celery", return_value={"status": "ok"}):
                assert self.view()._check_celery() == {"status": "ok"}

    @pytest.mark.django_db
    def test_db_failure_and_minio(self, client, settings):
        with mock.patch("apps.monitoring.views.connection.cursor", side_effect=DatabaseError("down")):
            assert self.view()._check_db()["status"] == "error"
        settings.MINIO_ENABLED = True
        boto3 = SimpleNamespace(client=mock.Mock(return_value=mock.Mock()))
        with mock.patch.dict(sys.modules, {"boto3": boto3}):
            assert self.view()._check_minio() == {"status": "ok"}
            boto3.client.return_value.list_buckets.side_effect = OSError("refused")
            assert self.view()._check_minio()["status"] == "error"
        with mock.patch.dict(sys.modules, {"boto3": None}):
            assert self.view()._check_minio()["status"] == "warning"
            assert "minio" in client.get("/api/health/").json()["checks"]


class TestDeployWarnings:
    def test_warnings_and_wal_archive_off(self, settings, monkeypatch):
        settings.DEBUG = False
        monkeypatch.setenv("DEMO_DATA", "true")
        with mock.patch.object(checks, "insecure_defaults", return_value=["слабый пароль"]):
            assert [w.id for w in checks.insecure_defaults_check(None)] == ["monitoring.W001"]
        assert any(w.id.startswith("monitoring.W1") for w in checks.dev_settings_check(None))
        cursor = mock.MagicMock()
        cursor.__enter__.return_value = cursor
        now = timezone.now()
        cursor.fetchone.side_effect = [(5, 0, None, None), ("off",), (5, 1, now, now - timedelta(days=1)), ("on",)]
        with mock.patch.object(health, "connection", SimpleNamespace(vendor="postgresql", cursor=lambda: cursor)):
            assert health.check_wal_archiver() is None  # архивация выключена
            assert health.check_wal_archiver() is None  # сбой был до последней успешной архивации
