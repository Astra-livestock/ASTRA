"""
Management-команды (.full-review T-M2): обслуживание, отзыв токенов,
healthcheck beat, повтор событий ВетИС, ручной бэкап.
"""
import io
import re

import pytest
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import override_settings
from rest_framework.test import APIClient

from apps.accounts.tests.factories import TenantFactory
from apps.integration.models import OutboxEvent


@pytest.mark.django_db
class TestSetMaintenance:
    def test_on_and_off(self):
        tenant = TenantFactory()
        call_command("set_maintenance", "--tenant", str(tenant.pk), stdout=io.StringIO())
        tenant.refresh_from_db()
        assert tenant.maintenance_mode is True
        call_command("set_maintenance", "--tenant", str(tenant.pk), "--off", stdout=io.StringIO())
        tenant.refresh_from_db()
        assert tenant.maintenance_mode is False

    def test_unknown_tenant(self):
        with pytest.raises(CommandError, match="не найден"):
            call_command("set_maintenance", "--tenant", "00000000-0000-0000-0000-000000000000")


@pytest.mark.django_db
@override_settings(SUPPORT_JWT_SIGNING_KEY="support-key-for-tests-0123456789")
def test_revoked_support_token_is_rejected_immediately():
    """issue_support_token → токен работает; revoke_token → тот же токен отвергается."""
    tenant = TenantFactory()
    out = io.StringIO()
    call_command("issue_support_token", "--email", "help@vendor.ru", "--role", "support",
                 "--tenant", str(tenant.pk), stdout=out)
    token = out.getvalue().strip().splitlines()[-1]
    jti = re.search(r"jti:\s+(\S+)", out.getvalue()).group(1)
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    assert api.get("/api/auth/me/").status_code == 200

    call_command("revoke_token", "--jti", jti, "--type", "support", "--reason", "тест", stdout=io.StringIO())
    assert api.get("/api/auth/me/").status_code == 401

    again = io.StringIO()
    call_command("revoke_token", "--jti", jti, "--type", "support", stdout=again)
    assert "уже в blacklist" in again.getvalue()


@pytest.mark.django_db
def test_check_heartbeat_exit_codes():
    from apps.monitoring.tasks.health import HEARTBEAT_KEY, heartbeat

    cache.delete(HEARTBEAT_KEY)
    with pytest.raises(SystemExit) as exc:
        call_command("check_heartbeat", stderr=io.StringIO())
    assert exc.value.code == 1
    heartbeat()
    out = io.StringIO()
    call_command("check_heartbeat", stdout=out)
    assert "heartbeat ok" in out.getvalue()


@pytest.mark.django_db
class TestVetisRetry:
    def _dead(self, tenant):
        event = OutboxEvent.objects.create(event_type="weighing.created", payload={}, tenant=tenant)
        event.mark_dead_letter("тест")
        return event

    def test_requires_selector(self):
        with pytest.raises(CommandError):
            call_command("vetis_retry")

    def test_dry_run_changes_nothing(self):
        event = self._dead(TenantFactory())
        out = io.StringIO()
        call_command("vetis_retry", "--status", "dead_letter", "--dry-run", stdout=out)
        event.refresh_from_db()
        assert event.status == OutboxEvent.EventStatus.DEAD_LETTER
        assert "будет повторено" in out.getvalue()

    def test_retry_by_tenant_only_touches_that_tenant(self):
        mine, other = self._dead(TenantFactory()), self._dead(TenantFactory())
        call_command("vetis_retry", "--status", "dead_letter", "--tenant", str(mine.tenant_id),
                     stdout=io.StringIO())
        mine.refresh_from_db()
        other.refresh_from_db()
        assert mine.status == OutboxEvent.EventStatus.PENDING
        assert other.status == OutboxEvent.EventStatus.DEAD_LETTER


def test_backup_now_failure_is_command_error(tmp_path, monkeypatch):
    from apps.monitoring.management.commands import backup_now
    from apps.monitoring.tasks.backup import BackupError

    def fail(*args, **kwargs):
        raise BackupError("pg_dump: disk full")

    monkeypatch.setattr(backup_now, "dump_database", fail)
    with override_settings(BACKUP_DIR=str(tmp_path)), pytest.raises(CommandError, match="disk full"):
        call_command("backup_now")
