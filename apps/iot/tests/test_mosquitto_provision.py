"""
Phase 3 (P0) — тесты для management-команды mosquitto_provision.

Покрываем:
    1. Создание новой записи в passwd + ACL для существующего устройства
    2. Идемпотентность: повторный запуск с тем же external_id обновляет, не дублирует
    3. Replace-on-rerun: новый хеш заменяет старый
    4. Валидация --tenant (несуществующий → ошибка)
    5. Валидация --external-id (несуществующее устройство → ошибка)
    6. Валидация формата external_id
    7. Безопасное MQTT-имя (двоеточия в MAC заменяются на _)
    8. dry-run не пишет файлы

Готовый хеш (--passwd-hash) делает тесты детерминированными.
"""
from __future__ import annotations

from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.accounts.tests.factories import TenantFactory
from apps.iot.tests.factories import IoTDeviceFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def tmp_passwd_files(tmp_path: Path):
    return tmp_path / "passwd", tmp_path / "aclfile"


@pytest.fixture
def device_with_safe_id():
    """Устройство с external_id без двоеточий — для базовых сценариев."""
    tenant = TenantFactory()
    return IoTDeviceFactory(tenant=tenant, external_id="sensor-001")


def _call(device, **kwargs):
    """Helper: готовый хеш, файлы во временном каталоге."""
    out = StringIO()
    err = StringIO()
    base = {
        "tenant": str(device.tenant.id),
        "external_id": device.external_id,
        "passwd_hash": "$7$101$dummy$base64hash",
        "stdout": out,
        "stderr": err,
    }
    base.update(kwargs)
    call_command("mosquitto_provision", **base)
    return out.getvalue(), err.getvalue()


class TestProvisionFresh:
    def test_creates_passwd_and_acl(self, tmp_passwd_files, device_with_safe_id):
        passwd, aclfile = tmp_passwd_files
        _call(
            device_with_safe_id,
            passwd_file=str(passwd),
            aclfile=str(aclfile),
        )

        passwd_text = passwd.read_text(encoding="utf-8")
        acl_text = aclfile.read_text(encoding="utf-8")

        assert "device_sensor-001:$7$101$dummy$base64hash" in passwd_text
        assert "user device_sensor-001" in acl_text
        assert f"farm/{device_with_safe_id.tenant.id}/devices/sensor-001/telemetry/+" in acl_text
        assert f"farm/{device_with_safe_id.tenant.id}/devices/sensor-001/state" in acl_text
        assert f"farm/{device_with_safe_id.tenant.id}/commands/sensor-001" in acl_text

    def test_passwd_file_mode_0640(self, tmp_passwd_files, device_with_safe_id):
        passwd, aclfile = tmp_passwd_files
        _call(
            device_with_safe_id,
            passwd_file=str(passwd),
            aclfile=str(aclfile),
        )
        # Mode проверяется только на POSIX. На Windows mode не настраивается.
        import os
        import sys
        if sys.platform != "win32":
            assert oct(os.stat(passwd).st_mode)[-3:] == "640"

    def test_metadata_marks_provisioned(self, tmp_passwd_files, device_with_safe_id):
        passwd, aclfile = tmp_passwd_files
        _call(
            device_with_safe_id,
            passwd_file=str(passwd),
            aclfile=str(aclfile),
        )
        device_with_safe_id.refresh_from_db()
        assert device_with_safe_id.metadata.get("mqtt_provisioned") is True
        assert device_with_safe_id.metadata.get("mqtt_user") == "device_sensor-001"


class TestProvisionIdempotency:
    def test_rerun_does_not_duplicate(self, tmp_passwd_files, device_with_safe_id):
        passwd, aclfile = tmp_passwd_files
        _call(device_with_safe_id, passwd_file=str(passwd), aclfile=str(aclfile))
        _call(device_with_safe_id, passwd_file=str(passwd), aclfile=str(aclfile))

        # passwd: только одна запись
        passwd_lines = [
            ln for ln in passwd.read_text(encoding="utf-8").splitlines()
            if ln.startswith("device_sensor-001:")
        ]
        assert len(passwd_lines) == 1

        # ACL: только один блок
        acl_text = aclfile.read_text(encoding="utf-8")
        assert acl_text.count("user device_sensor-001") == 1

    def test_rerun_replaces_hash(self, tmp_passwd_files, device_with_safe_id):
        passwd, aclfile = tmp_passwd_files
        _call(
            device_with_safe_id,
            passwd_file=str(passwd),
            aclfile=str(aclfile),
            passwd_hash="$7$101$old$oldhash",
        )
        _call(
            device_with_safe_id,
            passwd_file=str(passwd),
            aclfile=str(aclfile),
            passwd_hash="$7$101$new$newhash",
        )
        text = passwd.read_text(encoding="utf-8")
        assert "newhash" in text
        assert "oldhash" not in text


class TestProvisionValidation:
    def test_unknown_tenant_fails(self, tmp_passwd_files):
        passwd, aclfile = tmp_passwd_files
        with pytest.raises(CommandError, match="не найден"):
            call_command(
                "mosquitto_provision",
                tenant="00000000-0000-0000-0000-000000000000",
                external_id="x",
                passwd_hash="$7$dummy",
                passwd_file=str(passwd),
                aclfile=str(aclfile),
            )

    def test_invalid_tenant_uuid_fails(self, tmp_passwd_files):
        passwd, aclfile = tmp_passwd_files
        with pytest.raises(CommandError, match="UUID"):
            call_command(
                "mosquitto_provision",
                tenant="not-a-uuid",
                external_id="x",
                passwd_hash="$7$dummy",
                passwd_file=str(passwd),
                aclfile=str(aclfile),
            )

    def test_unknown_device_fails(self, tmp_passwd_files):
        passwd, aclfile = tmp_passwd_files
        tenant = TenantFactory()
        with pytest.raises(CommandError, match="не найден"):
            call_command(
                "mosquitto_provision",
                tenant=str(tenant.id),
                external_id="ghost-device",
                passwd_hash="$7$dummy",
                passwd_file=str(passwd),
                aclfile=str(aclfile),
            )

    def test_invalid_external_id_chars_rejected(self, tmp_passwd_files):
        passwd, aclfile = tmp_passwd_files
        tenant = TenantFactory()
        with pytest.raises(CommandError, match="недопустимые"):
            call_command(
                "mosquitto_provision",
                tenant=str(tenant.id),
                external_id="bad/external#id",
                passwd_hash="$7$dummy",
                passwd_file=str(passwd),
                aclfile=str(aclfile),
            )


class TestProvisionMacAddress:
    def test_mac_address_external_id_creates_safe_username(
        self, tmp_passwd_files
    ):
        """external_id с двоеточиями → пользователь с подчёркиваниями."""
        passwd, aclfile = tmp_passwd_files
        tenant = TenantFactory()
        device = IoTDeviceFactory(tenant=tenant, external_id="AA:BB:CC:DD:EE:FF")
        _call(device, passwd_file=str(passwd), aclfile=str(aclfile))

        passwd_text = passwd.read_text(encoding="utf-8")
        # В passwd-файле пользователь с заменёнными ':'
        assert "device_AA_BB_CC_DD_EE_FF:" in passwd_text

        # В ACL: пользователь с заменёнными ':', topic — оригинальный
        acl_text = aclfile.read_text(encoding="utf-8")
        assert "user device_AA_BB_CC_DD_EE_FF" in acl_text
        assert "devices/AA:BB:CC:DD:EE:FF/telemetry/+" in acl_text


class TestDryRun:
    def test_dry_run_does_not_write_files(self, tmp_passwd_files, device_with_safe_id):
        passwd, aclfile = tmp_passwd_files
        _call(
            device_with_safe_id,
            passwd_file=str(passwd),
            aclfile=str(aclfile),
            dry_run=True,
        )
        assert not passwd.exists()
        assert not aclfile.exists()


def test_hash_matches_mosquitto_passwd():
    """Эталон получен командой mosquitto_passwd из образа eclipse-mosquitto:2.0.21."""
    import base64

    from apps.iot.management.commands.mosquitto_provision import mosquitto_password_hash

    reference = ("$7$101$onZm3kUiJvkJkkXu$gljgTP+qAQIbi1p4+bvoMB9lezP0NxJN+Mejb+/8KXP4ZSd98iCuGlw9gBxN77N"
                 "/QeirGhEmC0x7AzDCQ7wc6Q==")
    salt = base64.b64decode(reference.split("$")[3])
    assert mosquitto_password_hash("s3cret-Пароль", salt=salt) == reference
    assert mosquitto_password_hash("x") != mosquitto_password_hash("x")  # соль случайная
