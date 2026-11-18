"""
Хранилище снимков камер: безопасные пути, PNG/PLY/XYZ с нормалями и
ошибками формата, манифесты, выгрузка записи в «облачное» хранилище.
"""
from unittest import mock

import numpy as np
import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import InMemoryStorage

from apps.cameras import storage

PTS = np.array([[0, 0, 1], [1, 2, 3]], dtype=np.float32)
COLORS = np.array([[255, 0, 0], [0, 255, 0]], dtype=np.uint8)
NORMALS = np.array([[0, 0, 1], [0, 1, 0]], dtype=np.float32)


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    return tmp_path / "media"


@pytest.fixture
def s3(media, settings):
    """Нелокальное хранилище за ленивой обёрткой default_storage, как S3 в боевых настройках."""
    settings.STORAGES = {**settings.STORAGES, "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"}}
    from django.core.files.storage import default_storage

    assert type(default_storage).__name__ == "DefaultStorage"
    assert isinstance(default_storage, InMemoryStorage)
    yield default_storage


class TestPaths:
    def test_safe_join_skips_empty(self):
        assert storage.safe_join(None, "", "a", "b/") == "a/b"
        assert storage.safe_join(None, " ") == ""

    def test_resolve_and_prefixes(self):
        with pytest.raises(ValueError):
            storage.resolve_absolute("")
        assert storage.counting_session_prefix("s1") == "counting_sessions/s1"
        assert storage.health_assessment_prefix("h1") == "health_assessments/h1"

    def test_write_exists_delete(self):
        with pytest.raises(ValueError):
            storage.write_bytes("x/y.bin", b"")
        storage.write_bytes("x/y.bin", b"1")
        assert storage.file_exists("x/y.bin")
        storage.delete_file("x/y.bin")
        storage.delete_file("x/y.bin")
        assert not storage.file_exists("x/y.bin")


class TestPng:
    def test_single_channel_and_bad_shape(self):
        assert storage.encode_png(np.zeros((4, 4, 1), dtype=np.uint8)).startswith(b"\x89PNG")
        with pytest.raises(ValueError):
            storage.encode_png(np.zeros((4, 4, 2), dtype=np.uint8))


class TestPly:
    @pytest.mark.parametrize("encode,decode", [
        (storage.encode_ply_ascii, storage.decode_ply_ascii),
        (storage.encode_ply_binary, storage.decode_ply_binary),
    ])
    def test_roundtrip_with_normals(self, encode, decode):
        data = encode(PTS, colors=COLORS, normals=NORMALS)
        xyz, cols, nrm = decode(data)
        np.testing.assert_allclose(xyz, PTS)
        np.testing.assert_array_equal(cols, COLORS)
        np.testing.assert_allclose(nrm, NORMALS)
        xyz2, _, _ = storage.decode_ply(data)
        np.testing.assert_allclose(xyz2, PTS)

    @pytest.mark.parametrize("encode", [storage.encode_ply_ascii, storage.encode_ply_binary])
    def test_shape_errors(self, encode):
        with pytest.raises(ValueError):
            encode(np.zeros((2, 2)))
        with pytest.raises(ValueError):
            encode(PTS, colors=np.zeros((3, 3)))
        with pytest.raises(ValueError):
            encode(PTS, normals=np.zeros((3, 3)))

    def test_ascii_format_errors(self):
        for bad in (b"", b"obj\n", b"ply\nformat binary_little_endian 1.0\n",
                    b"ply\nformat ascii 1.0\nelement vertex 1\n"):
            with pytest.raises(ValueError):
                storage.decode_ply_ascii(bad)

    def test_binary_format_errors(self):
        good = storage.encode_ply_binary(PTS)
        crlf = good.replace(b"\nend_header\n", b"\nend_header\r\n")
        np.testing.assert_allclose(storage.decode_ply_binary(crlf)[0], PTS)
        with pytest.raises(ValueError):
            storage.decode_ply_binary(b"ply\nformat binary_little_endian 1.0\n")
        with pytest.raises(ValueError):
            storage.decode_ply_binary(b"obj\nformat x\nend_header\n")
        with pytest.raises(ValueError):
            storage.decode_ply_binary(b"ply\nformat binary_big_endian 1.0\nend_header\n")
        with pytest.raises(ValueError):
            storage.decode_ply_binary(b"ply\nformat binary_little_endian 1.0\nelement vertex 1\n"
                                      b"property quad x\nend_header\n")
        with pytest.raises(ValueError):
            storage.decode_ply(b"not a ply at all")


class TestXyz:
    def test_roundtrip_and_errors(self):
        xyz, cols = storage.decode_xyz(storage.encode_xyz(PTS))
        np.testing.assert_allclose(xyz, PTS)
        assert cols is None
        assert storage.decode_xyz(b"\n")[0].shape == (0, 3)
        with pytest.raises(ValueError):
            storage.encode_xyz(np.zeros((2, 2)))
        with pytest.raises(ValueError):
            storage.encode_xyz(PTS, colors=np.zeros((3, 3)))


class TestManifests:
    def test_capture_metadata_and_recording_manifest(self):
        stored = storage.write_capture_metadata("captures/s1", "c1", {"a": "б"})
        assert stored.relative_path == "captures/s1/metadata/c1.json"
        assert storage.read_recording_manifest("recordings/none") is None
        storage.write_bytes("recordings/r1/manifest.json", b"{broken")
        assert storage.read_recording_manifest("recordings/r1") is None
        storage.write_bytes("recordings/r2/manifest.json", b'{"frames": 3}')
        assert storage.read_recording_manifest("recordings/r2") == {"frames": 3}

    def test_multi_manifest_missing_and_broken(self):
        assert storage.read_multi_camera_manifest("multi/none") is None
        storage.write_bytes("multi/m1/manifest.json", b"\xff\xfe")
        assert storage.read_multi_camera_manifest("multi/m1") is None


class TestCloudStorage:
    def test_lazy_default_storage_is_detected(self, s3, media):
        """F-020: ленивая обёртка DefaultStorage не должна выглядеть локальной."""
        assert not storage.is_local_storage()
        path = storage.absolute_path_for_recorder("recordings/r1")
        assert path.startswith(str((media / ".recording_staging").resolve()))
        with pytest.raises(ValueError):
            storage.absolute_path_for_recorder("recordings/../../x")

    def test_local_storage_detected(self, media):
        assert storage.is_local_storage()
        assert storage.absolute_path_for_recorder("recordings/r1") == str((media / "recordings" / "r1").resolve())

    def test_ingest_uploads_verifies_and_retries(self, s3, tmp_path):
        src = tmp_path / "rec"
        (src / "rgb").mkdir(parents=True)
        (src / "rgb" / "0001.png").write_bytes(b"png")
        (src / "rgb.mp4").write_bytes(b"video-bytes")
        s3.save("recordings/r1/rgb.mp4", ContentFile(b"vid"))  # обрыв прошлой выгрузки
        s3.save("recordings/r1/rgb/0001.png", ContentFile(b"png"))  # уже выгружен
        with mock.patch.object(s3, "save", wraps=s3.save) as save:
            out = storage.ingest_recording_files_into_storage(src, "recordings/r1")
        assert out == {"rgb.mp4": "recordings/r1/rgb.mp4", "rgb/0001.png": "recordings/r1/rgb/0001.png"}
        assert [c.args[0] for c in save.call_args_list] == ["recordings/r1/rgb.mp4"]  # готовый файл не дублируется
        assert s3.open("recordings/r1/rgb.mp4").read() == b"video-bytes"
        assert not src.exists()  # локальная копия удалена только после проверки
        assert storage.ingest_recording_files_into_storage(tmp_path / "missing", "recordings/r1") == {}

    def test_ingest_failure_keeps_local_files(self, s3, tmp_path):
        src = tmp_path / "rec"
        src.mkdir()
        (src / "rgb.mp4").write_bytes(b"video")
        with mock.patch.object(s3, "size", return_value=1), pytest.raises(storage.RecordingUploadError):
            storage.ingest_recording_files_into_storage(src, "recordings/r2")
        assert (src / "rgb.mp4").exists()

    def test_ensure_dirs(self, media, s3):
        storage.ensure_local_media_dirs()
        assert not (media / "captures").exists()

    def test_ensure_dirs_local(self, media):
        storage.ensure_local_media_dirs()
        assert (media / "captures").is_dir()

    def test_file_url_errors(self):
        with mock.patch.object(storage.default_storage, "url", side_effect=NotImplementedError):
            assert storage.file_url("a.png") is None
