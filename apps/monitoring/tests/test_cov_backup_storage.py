"""Бэкап файлов при нелокальном хранилище (S3) и возврат после восстановления (T-21, F-018)."""
import tarfile

import pytest
from django.core.files.base import ContentFile
from django.core.management import CommandError, call_command

from apps.monitoring.tasks import backup


@pytest.fixture
def s3(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    settings.STORAGES = {**settings.STORAGES, "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"}}
    from django.core.files.storage import default_storage

    return default_storage


def test_archive_includes_storage_objects(s3, tmp_path):
    s3.save("attachments/scan.pdf", ContentFile(b"%PDF"))
    s3.save("photos/a/b.jpg", ContentFile(b"jpg"))
    s3.save("pdfs/tmp.pdf", ContentFile(b"tmp"))
    archive = backup.archive_media(str(tmp_path), "ts")
    with tarfile.open(archive) as tar:
        names = tar.getnames()
        assert tar.extractfile("media/photos/a/b.jpg").read() == b"jpg"
    assert "media/attachments/scan.pdf" in names
    assert "media/pdfs/tmp.pdf" not in names


def test_upload_media_to_storage(s3, tmp_path, capsys):
    root = tmp_path / "media"
    (root / "attachments").mkdir(parents=True)
    (root / "attachments" / "scan.pdf").write_bytes(b"%PDF-1")
    (root / "photos").mkdir()
    (root / "photos" / "same.jpg").write_bytes(b"jpg")
    (root / "pdfs").mkdir()
    (root / "pdfs" / "skip.pdf").write_bytes(b"x")
    (root / ".recording_staging").mkdir()
    (root / ".recording_staging" / "x.mp4").write_bytes(b"x")
    s3.save("photos/same.jpg", ContentFile(b"jpg"))
    s3.save("attachments/scan.pdf", ContentFile(b"old"))  # неполный объект заменяется
    call_command("upload_media_to_storage")
    assert "Загружено: 1, уже были в хранилище: 1" in capsys.readouterr().out
    assert s3.open("attachments/scan.pdf").read() == b"%PDF-1"
    assert not s3.exists("pdfs/skip.pdf") and not s3.exists(".recording_staging/x.mp4")

    from unittest import mock

    with mock.patch.object(s3, "size", return_value=0), pytest.raises(CommandError):
        call_command("upload_media_to_storage")


def test_upload_media_local_storage_is_noop(settings, tmp_path, capsys):
    settings.MEDIA_ROOT = str(tmp_path)
    call_command("upload_media_to_storage")
    assert "локальное" in capsys.readouterr().out
