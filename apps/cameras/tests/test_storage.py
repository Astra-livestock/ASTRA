"""Тесты storage layer."""
import numpy as np
import pytest

from apps.cameras import storage


class TestSafeJoin:
    def test_basic(self):
        assert storage.safe_join("a", "b", "c") == "a/b/c"

    def test_normalizes_slashes(self):
        assert storage.safe_join("a/b", "c") == "a/b/c"
        assert storage.safe_join("a\\b", "c") == "a/b/c"

    def test_rejects_absolute(self):
        with pytest.raises(ValueError):
            storage.safe_join("/etc", "passwd")

    def test_rejects_traversal(self):
        with pytest.raises(ValueError):
            storage.safe_join("a", "..", "b")
        with pytest.raises(ValueError):
            storage.safe_join("..")

    def test_rejects_null_byte(self):
        with pytest.raises(ValueError):
            storage.safe_join("a", "b\x00c")

    def test_rejects_unsafe_chars(self):
        with pytest.raises(ValueError):
            storage.safe_join("a", "b;rm -rf /")


class TestSessionPrefix:
    def test_known_animal(self):
        p = storage.session_prefix(species_code="sheep", animal_id="aaaa", session_id="bbbb")
        assert p == "captures/sheep/aaaa/bbbb"

    def test_unknown_animal(self):
        p = storage.session_prefix(species_code="cattle_dairy", animal_id=None, session_id="bbbb")
        assert p == "captures/cattle_dairy/unknown/bbbb"

    def test_unknown_species(self):
        p = storage.session_prefix(species_code=None, animal_id=None, session_id="bbbb")
        assert p == "captures/unknown/unknown/bbbb"


class TestCapturePath:
    def test_rgb(self):
        prefix = "captures/sheep/unknown/sess1"
        p = storage.capture_path(prefix, "rgb", "cap1", "png")
        assert p == "captures/sheep/unknown/sess1/rgb/cap1.png"

    def test_depth(self):
        prefix = "captures/sheep/unknown/sess1"
        p = storage.capture_path(prefix, "depth", "cap2", "npy")
        assert p == "captures/sheep/unknown/sess1/depth/cap2.npy"

    def test_point_map(self):
        prefix = "captures/sheep/unknown/sess1"
        p = storage.capture_path(prefix, "point_map", "cap3", "png")
        assert p == "captures/sheep/unknown/sess1/point_maps/cap3.png"


class TestPointCloudPath:
    def test_raw_ply(self):
        prefix = "captures/sheep/unknown/sess1"
        p = storage.point_cloud_path(prefix, "raw", "pc1", "ply")
        assert p == "captures/sheep/unknown/sess1/point_cloud_raw/pc1.ply"

    def test_reconstructed(self):
        prefix = "captures/sheep/unknown/sess1"
        p = storage.point_cloud_path(prefix, "reconstructed", "pc2", "ply")
        assert p == "captures/sheep/unknown/sess1/point_cloud_reconstructed/pc2.ply"


class TestEncoders:
    def test_encode_png_rgb(self):
        arr = np.zeros((4, 4, 3), dtype=np.uint8)
        arr[1, 1] = [255, 0, 0]
        png = storage.encode_png(arr)
        assert png[:8] == b"\x89PNG\r\n\x1a\n"

    def test_encode_png_depth(self):
        depth = np.array([[0.5, 1.0], [2.0, 3.5]], dtype=np.float32)
        png = storage.encode_png_depth(depth)
        assert png[:8] == b"\x89PNG\r\n\x1a\n"

    def test_encode_decode_npy(self):
        arr = np.arange(12, dtype=np.float32).reshape(3, 4)
        data = storage.encode_npy(arr)
        restored = storage.decode_npy(data)
        assert (restored == arr).all()
        assert restored.dtype == np.float32

    def test_encode_decode_ply(self):
        pts = np.array([[0, 0, 1], [1, 0, 1], [0, 1, 2]], dtype=np.float32)
        cols = np.array([[255, 0, 0], [0, 255, 0], [0, 0, 255]], dtype=np.uint8)
        data = storage.encode_ply_ascii(pts, colors=cols)
        assert data.startswith(b"ply\n")
        pts2, cols2, _ = storage.decode_ply_ascii(data)
        assert pts2.shape == pts.shape
        np_close = np.allclose(pts2, pts, atol=1e-4)
        assert np_close
        assert cols2 is not None
        assert (cols2 == cols).all()

    def test_encode_ply_no_colors(self):
        pts = np.array([[0, 0, 1]], dtype=np.float32)
        data = storage.encode_ply_ascii(pts)
        pts2, cols2, _ = storage.decode_ply_ascii(data)
        assert pts2.shape == (1, 3)
        assert cols2 is None


class TestResolveAbsolute:
    def test_within_media_root(self, settings, tmp_path):
        settings.MEDIA_ROOT = str(tmp_path)
        p = storage.resolve_absolute("captures/sheep/x/y/rgb/test.png")
        assert str(p).startswith(str(tmp_path))

    def test_rejects_traversal(self, settings, tmp_path):
        settings.MEDIA_ROOT = str(tmp_path)
        # safe_join не пропустит, но resolve_absolute дополнительно проверяет.
        with pytest.raises(ValueError):
            storage.resolve_absolute("../etc/passwd")
