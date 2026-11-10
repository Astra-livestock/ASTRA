"""
Бэкапы (.full-review Q-C4, OPS-C1, T-C2): битый дамп не выдаёт себя за
удачный, сбой не теряется, старые копии не удаляются при сбое.
"""
import os
import subprocess
import tarfile
import time

import pytest
from django.test import override_settings

from apps.accounts.tests.factories import UserFactory
from apps.monitoring.tasks import backup


class _Proc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def _fake_run(dump_rc=0, list_rc=0, list_stdout="; TABLE DATA public core_animal"):
    def run(cmd, **kwargs):
        if cmd[0] == "pg_dump":
            path = cmd[cmd.index("-f") + 1]
            with open(path, "wb") as fh:
                fh.write(b"PGDMP partial")
            return _Proc(dump_rc, stderr="disk full" if dump_rc else "")
        if cmd[0] == "pg_restore":
            return _Proc(list_rc, stdout=list_stdout, stderr="bad header" if list_rc else "")
        raise AssertionError(cmd)
    return run


def test_successful_dump_is_verified_and_renamed(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", _fake_run())
    path = backup.dump_database(str(tmp_path), "20260101_020000")
    assert path.name == "farmdb_20260101_020000.dump"
    assert path.exists()
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("kwargs", [{"dump_rc": 1}, {"list_rc": 1}, {"list_stdout": "empty"}])
def test_failed_or_corrupt_dump_leaves_no_backup_file(tmp_path, monkeypatch, kwargs):
    monkeypatch.setattr(subprocess, "run", _fake_run(**kwargs))
    with pytest.raises(backup.BackupError):
        backup.dump_database(str(tmp_path), "20260101_020000")
    assert list(tmp_path.iterdir()) == []


def test_media_archive_excludes_temporary_files(tmp_path):
    media = tmp_path / "media"
    (media / "attachments").mkdir(parents=True)
    (media / "attachments" / "scan.pdf").write_bytes(b"x")
    (media / "pdfs" / "exports").mkdir(parents=True)
    (media / "pdfs" / "exports" / "tmp.pdf").write_bytes(b"x")
    out = tmp_path / "out"
    out.mkdir()
    with override_settings(MEDIA_ROOT=str(media)):
        archive = backup.archive_media(str(out), "ts")
    names = tarfile.open(archive).getnames()
    assert "media/attachments/scan.pdf" in names
    assert not any(n.startswith("media/pdfs") for n in names)


@pytest.mark.django_db
def test_final_failure_notifies_admins_and_keeps_old_backups(tmp_path, monkeypatch):
    from apps.notifications.models import Notification

    admin = UserFactory(role="admin")
    old = tmp_path / "farmdb_20200101_020000.dump"
    old.write_bytes(b"old")
    os.utime(old, (time.time() - 30 * 86400,) * 2)
    monkeypatch.setattr(subprocess, "run", _fake_run(dump_rc=1))

    with override_settings(BACKUP_DIR=str(tmp_path), CELERY_TASK_ALWAYS_EAGER=True):
        task = backup.daily_backup
        monkeypatch.setattr(task, "max_retries", 0)
        with pytest.raises(backup.BackupError):
            task.apply(throw=True)

    assert Notification.objects.filter(user=admin, title="Ошибка резервного копирования").exists()
    assert old.exists(), "старые бэкапы нельзя удалять, если свежий не создан"


def test_cleanup_keeps_recent_and_removes_old(tmp_path):
    fresh = tmp_path / "farmdb_new.dump"
    fresh.write_bytes(b"x")
    stale = tmp_path / "media_old.tar.gz"
    stale.write_bytes(b"x")
    os.utime(stale, (time.time() - 10 * 86400,) * 2)
    assert backup.cleanup_old_backups(str(tmp_path), keep_days=7) == 1
    assert fresh.exists() and not stale.exists()


@pytest.mark.skipif(not __import__("shutil").which("openssl"), reason="нужен openssl")
def test_backup_encryption_roundtrip(tmp_path, settings):
    """L-7: с BACKUP_PASSPHRASE бэкап шифруется и расшифровывается тем же паролем."""
    import os
    import subprocess

    settings.BACKUP_PASSPHRASE = "correct horse battery staple"
    plain = tmp_path / "farmdb_x.dump"
    plain.write_bytes(b"PGDMP secret data")
    enc = backup.encrypt_if_configured(plain)
    assert enc.name.endswith(".enc") and not plain.exists()
    assert b"secret data" not in enc.read_bytes()
    out = tmp_path / "back.dump"
    subprocess.run(["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "200000",
                    "-pass", "env:BACKUP_PASSPHRASE", "-in", str(enc), "-out", str(out)],
                   check=True, env={**os.environ, "BACKUP_PASSPHRASE": settings.BACKUP_PASSPHRASE})
    assert out.read_bytes() == b"PGDMP secret data"


def test_lsn_to_wal_name():
    from apps.monitoring.tasks.basebackup import lsn_to_wal_name

    assert lsn_to_wal_name("0", "2000028", 1) == "000000010000000000000002"
    assert lsn_to_wal_name("1A", "FF000000", 3) == "000000030000001A000000FF"


def test_base_backup_freshness_check(tmp_path):
    from apps.monitoring.tasks.health import check_base_backup_freshness

    assert "Нет базовой копии" in check_base_backup_freshness(str(tmp_path))
    base = tmp_path / "base_20260101_030000"
    base.mkdir()
    assert check_base_backup_freshness(str(tmp_path)) is None
    os.utime(base, (time.time() - 10 * 86400,) * 2)
    assert "10 дн." in check_base_backup_freshness(str(tmp_path))
    (tmp_path / "base_20260201_030000.tmp").mkdir()  # незавершённая копия не считается
    assert "base_20260101_030000" in check_base_backup_freshness(str(tmp_path))


def test_base_backup_retention_writes_wal_marker(tmp_path):
    from apps.monitoring.tasks.basebackup import apply_retention

    for i, wal in enumerate(["000000010000000000000003", "000000010000000000000009", "00000001000000000000000F"]):
        d = tmp_path / f"base_2026010{i}_030000"
        d.mkdir()
        (d / "START_WAL").write_text(wal)
    keep_from = apply_retention(str(tmp_path), keep=2)
    assert keep_from == "000000010000000000000009"
    assert (tmp_path / ".wal_keep_from").read_text() == keep_from
    assert not (tmp_path / "base_20260100_030000").exists()
