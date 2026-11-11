"""
Тесты VideoFileCameraAdapter — синтетического «камеры из видеофайла».

Эти тесты НЕ требуют реального видеофайла: проверяют статичную логику
(SDK availability, list_devices, ошибки конфигурации, путь-резолвер).
Полноценные тесты чтения кадров требуют cv2 + готовый mp4 — они помечены
skip'ом до наличия sample-файла.
"""
from __future__ import annotations

import os

import pytest

from apps.cameras.adapters.base import (
    CameraError,
    NotSupportedError,
    SdkUnavailableError,
)
from apps.cameras.adapters.video_file import VideoFileCameraAdapter, _resolve_video_path


class TestStaticInterface:
    def test_kind_constant(self):
        assert VideoFileCameraAdapter.KIND == "video_file"

    def test_list_devices_empty(self):
        # Discovery невозможна — пользователь явно регистрирует mp4.
        assert VideoFileCameraAdapter.list_devices() == []

    def test_sdk_available_matches_cv2(self):
        try:
            import cv2  # noqa: F401
            assert VideoFileCameraAdapter.is_sdk_available() is True
        except ImportError:
            assert VideoFileCameraAdapter.is_sdk_available() is False


class TestConfigValidation:
    def test_open_without_file_path(self):
        adapter = VideoFileCameraAdapter(serial="x", config={"file_path": ""})
        # Без cv2 поднимется SdkUnavailableError первым.
        with pytest.raises((CameraError, SdkUnavailableError)):
            adapter.open_camera()

    def test_open_missing_file(self, tmp_path):
        try:
            import cv2  # noqa: F401
        except ImportError:
            pytest.skip("cv2 не установлен — SdkUnavailableError перехватит первым")
        adapter = VideoFileCameraAdapter(
            serial="x",
            config={"file_path": str(tmp_path / "no_such.mp4")},
        )
        with pytest.raises(CameraError, match="не найден"):
            adapter.open_camera()


class TestCapabilities:
    def test_depth_unsupported(self):
        adapter = VideoFileCameraAdapter(serial="x")
        with pytest.raises(NotSupportedError):
            adapter.capture_depth()

    def test_point_map_unsupported(self):
        adapter = VideoFileCameraAdapter(serial="x")
        with pytest.raises(NotSupportedError):
            adapter.capture_point_map()

    def test_point_cloud_unsupported(self):
        adapter = VideoFileCameraAdapter(serial="x")
        with pytest.raises(NotSupportedError):
            adapter.capture_point_cloud_raw()


class TestPathResolver:
    def test_absolute_existing(self, tmp_path):
        f = tmp_path / "v.mp4"
        f.write_bytes(b"x")
        assert _resolve_video_path(str(f)) == str(f)

    def test_missing_raises(self):
        with pytest.raises(CameraError, match="не найден"):
            _resolve_video_path("/no/such/file.mp4")

    def test_empty_raises(self):
        with pytest.raises(CameraError, match="обязателен"):
            _resolve_video_path("")


@pytest.mark.skipif(
    True,
    reason="Требует реальный sample.mp4 — запускается вручную после "
           "`python scripts/generate_sample_video.py`.",
)
class TestEndToEnd:
    def test_open_read_loop_release(self, tmp_path):
        """Smoke: открыть → прочитать пару кадров → закрыть; не должно течь."""
        try:
            import cv2  # noqa: F401
        except ImportError:
            pytest.skip("cv2 не установлен")
        sample = os.environ.get("CV_DEMO_SAMPLE_MP4")
        if not sample or not os.path.exists(sample):
            pytest.skip("CV_DEMO_SAMPLE_MP4 не задан")
        a = VideoFileCameraAdapter(
            serial="t",
            config={"file_path": sample, "loop": True, "target_fps": 5},
        )
        a.open_camera()
        try:
            for _ in range(3):
                f = a.capture_rgb()
                assert f.rgb is not None
                assert f.rgb.ndim == 3
        finally:
            a.close_camera()
            assert not a.is_open()


class TestManagerRegistration:
    def test_kind_registered_in_manager(self):
        from apps.cameras.adapters.manager import KIND_TO_ADAPTER, get_adapter_class

        assert "video_file" in KIND_TO_ADAPTER
        assert get_adapter_class("video_file") is VideoFileCameraAdapter
