"""
Тесты scripts/prepare_dataset.py — sampling, dedup, blur-фильтр.

Скрипт автономный (без Django), но использует cv2 — поэтому если cv2 нет,
часть тестов skip. Тестов про реальный видеофайл нет (нужен fixture-видео).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

# Скрипт не пакет — добавим scripts/ в sys.path для импорта.
SCRIPTS_DIR = Path(__file__).resolve().parents[3] / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))


def _np_or_skip():
    np = pytest.importorskip("numpy")
    return np


class TestSimplePhash:
    def test_identical_frames_same_hash(self):
        np = _np_or_skip()
        from prepare_dataset import _hamming, _simple_phash

        rgb = (np.random.RandomState(42).rand(50, 50, 3) * 255).astype("uint8")
        h1 = _simple_phash(rgb)
        h2 = _simple_phash(rgb)
        assert h1 == h2
        assert _hamming(h1, h2) == 0

    def test_different_frames_different_hash(self):
        np = _np_or_skip()
        from prepare_dataset import _hamming, _simple_phash

        rgb_a = (np.random.RandomState(1).rand(50, 50, 3) * 255).astype("uint8")
        rgb_b = (np.random.RandomState(2).rand(50, 50, 3) * 255).astype("uint8")
        h_a = _simple_phash(rgb_a)
        h_b = _simple_phash(rgb_b)
        # Случайные кадры → большое hamming distance (>= 5 типично для 64-bit hash).
        assert _hamming(h_a, h_b) >= 5


class TestLaplacianVariance:
    def test_blurred_lower_than_sharp(self):
        np = _np_or_skip()
        cv2 = pytest.importorskip("cv2")
        from prepare_dataset import _laplacian_variance

        sharp = (np.random.RandomState(0).rand(100, 100, 3) * 255).astype("uint8")
        blurred = cv2.GaussianBlur(sharp, (15, 15), 5)
        v_sharp = _laplacian_variance(sharp)
        v_blur = _laplacian_variance(blurred)
        assert v_sharp > v_blur


class TestCollectVideos:
    def test_empty_dir_returns_empty_list(self, tmp_path):
        from prepare_dataset import collect_videos

        assert collect_videos(tmp_path) == []

    def test_filters_by_extension(self, tmp_path):
        from prepare_dataset import collect_videos

        (tmp_path / "a.mp4").write_bytes(b"x")
        (tmp_path / "b.txt").write_bytes(b"x")
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "c.webm").write_bytes(b"x")
        result = collect_videos(tmp_path)
        names = sorted(p.name for p in result)
        assert names == ["a.mp4", "c.webm"]


class TestFileSha256:
    def test_known_value(self, tmp_path):
        from prepare_dataset import file_sha256

        f = tmp_path / "x"
        f.write_bytes(b"hello")
        assert file_sha256(f) == "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
