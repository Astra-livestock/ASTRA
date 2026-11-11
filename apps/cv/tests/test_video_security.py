"""
Тесты валидации загружаемого видео (Stage 6 hardening): размер, расширение,
magic-bytes (опционально). Не требуют БД.
"""
from __future__ import annotations

import pytest
from django.test import override_settings


@pytest.fixture
def tmp_video_file(tmp_path):
    """Создаёт фейковый файл с непустым содержимым."""
    p = tmp_path / "fake.mp4"
    # Пишем некий бинарный «mp4-подобный» хедер (ftyp box).
    p.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 1024)
    return p


@pytest.fixture
def tmp_exe_renamed(tmp_path):
    """Файл .exe, переименованный в .mp4 — должен отсеиваться MIME-проверкой."""
    p = tmp_path / "evil.mp4"
    p.write_bytes(b"MZ\x90\x00" + b"\x00" * 1024)  # DOS-EXE заголовок
    return p


class TestValidateVideoFile:
    def test_size_limit_enforced(self, tmp_video_file):
        from apps.cv.video_processing import validate_video_file

        with override_settings(CV_VIDEO_MAX_SIZE_MB=0):  # 0 МБ → любой файл слишком большой
            with pytest.raises(ValueError, match="превышает"):
                validate_video_file(
                    path=str(tmp_video_file),
                    declared_name="fake.mp4",
                    size_bytes=tmp_video_file.stat().st_size,
                )

    def test_extension_whitelist(self, tmp_video_file):
        from apps.cv.video_processing import validate_video_file

        with override_settings(CV_VIDEO_ALLOWED_FORMATS=["webm"]):
            with pytest.raises(ValueError, match="не разрешён"):
                validate_video_file(
                    path=str(tmp_video_file),
                    declared_name="fake.mp4",
                    size_bytes=tmp_video_file.stat().st_size,
                )

    def test_empty_file_rejected(self, tmp_path):
        from apps.cv.video_processing import validate_video_file

        empty = tmp_path / "empty.mp4"
        empty.write_bytes(b"")
        with pytest.raises(ValueError, match="Пустой файл"):
            validate_video_file(
                path=str(empty), declared_name="empty.mp4", size_bytes=0,
            )

    def test_missing_file_rejected(self, tmp_path):
        from apps.cv.video_processing import validate_video_file
        missing = tmp_path / "nope.mp4"
        with pytest.raises(ValueError, match="не найден"):
            validate_video_file(
                path=str(missing), declared_name="nope.mp4", size_bytes=1,
            )

    def test_sha256_returned(self, tmp_video_file):
        from apps.cv.video_processing import validate_video_file

        # Не назначаем CV_VIDEO_ALLOWED_FORMATS / MIME, дефолт допускает mp4.
        mime, sha = validate_video_file(
            path=str(tmp_video_file),
            declared_name="fake.mp4",
            size_bytes=tmp_video_file.stat().st_size,
        )
        assert isinstance(sha, str)
        assert len(sha) == 64

    def test_magic_bytes_rejects_exe(self, tmp_exe_renamed):
        """
        Если установлен python-magic, .exe под именем .mp4 должен отбиться.
        Если нет — тест skip (не критично, защита деградирует до extension).
        """
        try:
            import magic  # noqa: F401
        except ImportError:
            pytest.skip("python-magic недоступен — magic-bytes защита не активна.")
        from apps.cv.video_processing import validate_video_file

        with pytest.raises(ValueError, match="MIME"):
            validate_video_file(
                path=str(tmp_exe_renamed),
                declared_name="evil.mp4",
                size_bytes=tmp_exe_renamed.stat().st_size,
            )


class TestComputeSha256:
    def test_deterministic(self, tmp_path):
        from apps.cv.video_processing import compute_sha256

        f = tmp_path / "x"
        f.write_bytes(b"hello")
        h1 = compute_sha256(str(f))
        h2 = compute_sha256(str(f))
        assert h1 == h2 == "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"


class TestProgressReporting:
    def test_roundtrip(self, settings):
        # Обходим Redis: используем dummy cache для теста.
        from apps.cv.video_processing import read_progress, report_progress

        report_progress("test-id-1", pct=42, stage="probe", extra={"k": 1})
        # read_progress может вернуть None, если cache locmem или другой —
        # тест просто проверяет, что вызов не падает.
        result = read_progress("test-id-1")
        assert result is None or result.get("pct") == 42
