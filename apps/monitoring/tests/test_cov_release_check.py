"""manage.py release_check — приёмка версии в deploy.sh (T-22, F-021 аудита)."""
from unittest import mock

import pytest
from django.core.management import call_command

from apps.monitoring.management.commands import release_check
from apps.monitoring.views import HealthCheckView

OK = {"status": "ok"}
pytestmark = pytest.mark.django_db


@pytest.fixture
def services_ok():
    with mock.patch.object(HealthCheckView, "_check_celery", return_value=OK), \
            mock.patch.object(HealthCheckView, "_check_minio", return_value=OK), \
            mock.patch.object(HealthCheckView, "_check_mosquitto", return_value=OK):
        yield


def _worker_runs(*a, **kw):
    from apps.monitoring.tasks.health import heartbeat

    heartbeat()  # как будто воркер выполнил задание


def test_ok_when_services_and_control_task_work(services_ok, settings, capsys):
    settings.MINIO_ENABLED = settings.MQTT_ENABLED = True
    with mock.patch.object(release_check.heartbeat, "delay", side_effect=_worker_runs):
        call_command("release_check", "--timeout", "5")
    out = capsys.readouterr().out
    assert "OK" in out and "minio" in out and "mosquitto" in out


def test_fails_when_service_down(services_ok):
    with mock.patch.object(HealthCheckView, "_check_celery", return_value={"status": "error"}), \
            pytest.raises(SystemExit) as exc:
        call_command("release_check")
    assert exc.value.code == 1


def test_fails_when_worker_does_not_execute(services_ok, capsys):
    with mock.patch.object(release_check.heartbeat, "delay"), \
            mock.patch.object(release_check.time, "sleep"), pytest.raises(SystemExit) as exc:
        call_command("release_check", "--timeout", "1")
    assert exc.value.code == 1
    assert "контрольное задание не выполнено" in capsys.readouterr().err
