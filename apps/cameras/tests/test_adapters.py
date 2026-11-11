"""
Тесты для адаптеров камер. MockCameraAdapter тестируется как полноценный
production-интерфейс. ZED 2i / RealSense — только проверка graceful degradation
без SDK (так как реальный SDK не доступен в CI).
"""
import pytest

from apps.cameras.adapters import (
    CameraManager,
    MockCameraAdapter,
    NotSupportedError,
    RealSenseD435CameraAdapter,
    SdkUnavailableError,
    Zed2iCameraAdapter,
    get_adapter_class,
    list_all_devices,
)


# ---------------------------------------------------------------------------
# Mock
# ---------------------------------------------------------------------------
class TestMockCameraAdapter:
    def test_list_devices_returns_one(self):
        devices = MockCameraAdapter.list_devices()
        assert len(devices) == 1
        assert devices[0].kind == "mock"
        assert devices[0].supports_rgb
        assert devices[0].supports_depth
        assert devices[0].supports_point_cloud

    def test_open_close_idempotent(self):
        adapter = MockCameraAdapter()
        adapter.open_camera()
        adapter.open_camera()  # повторный — не падает
        assert adapter.is_open()
        adapter.close_camera()
        adapter.close_camera()
        assert not adapter.is_open()

    def test_capture_rgb(self):
        adapter = MockCameraAdapter(config={"resolution": (320, 240)})
        adapter.open_camera()
        frame = adapter.capture_rgb()
        assert frame.is_mock is True
        assert frame.rgb is not None
        assert frame.rgb.shape == (240, 320, 3)
        assert frame.rgb.dtype.name == "uint8"
        assert frame.intrinsics
        assert frame.timestamp

    def test_capture_depth(self):
        adapter = MockCameraAdapter(config={"resolution": (320, 240)})
        adapter.open_camera()
        frame = adapter.capture_depth()
        assert frame.is_mock
        assert frame.depth is not None
        assert frame.depth.shape == (240, 320)
        assert frame.depth.dtype.name == "float32"

    def test_capture_point_cloud(self):
        adapter = MockCameraAdapter(config={"resolution": (160, 120)})
        adapter.open_camera()
        frame = adapter.capture_point_cloud_raw()
        assert frame.is_mock
        assert frame.point_cloud is not None
        assert frame.point_cloud.shape[1] == 3
        assert frame.point_cloud.dtype.name == "float32"
        # Все точки имеют положительную глубину.

        assert (frame.point_cloud[:, 2] > 0).all()

    def test_capture_synchronized(self):
        adapter = MockCameraAdapter(config={"resolution": (160, 120)})
        adapter.open_camera()
        frame = adapter.capture_synchronized()
        assert frame.has_rgb()
        assert frame.has_depth()
        assert frame.has_point_cloud()
        assert frame.is_mock

    def test_context_manager(self):
        with MockCameraAdapter() as adapter:
            assert adapter.is_open()
            frame = adapter.capture_rgb()
            assert frame.is_mock
        assert not adapter.is_open()


# ---------------------------------------------------------------------------
# RealSense / ZED — graceful degradation (без SDK в CI)
# ---------------------------------------------------------------------------
class TestRealSenseGracefulDegradation:
    def test_is_sdk_available(self):
        # В CI pyrealsense2 не установлен → False. На машине с SDK → True.
        assert isinstance(RealSenseD435CameraAdapter.is_sdk_available(), bool)

    def test_list_devices_empty_without_sdk(self, monkeypatch):
        # Принудительно "ломаем" SDK, чтобы убедиться, что список пуст.
        monkeypatch.setattr(
            "apps.cameras.adapters.realsense._try_import_pyrealsense",
            lambda: None,
        )
        assert RealSenseD435CameraAdapter.list_devices() == []

    def test_open_without_sdk_raises(self, monkeypatch):
        monkeypatch.setattr(
            "apps.cameras.adapters.realsense._try_import_pyrealsense",
            lambda: None,
        )
        adapter = RealSenseD435CameraAdapter()
        with pytest.raises(SdkUnavailableError):
            adapter.open_camera()


class TestZedGracefulDegradation:
    def test_is_sdk_available(self):
        assert isinstance(Zed2iCameraAdapter.is_sdk_available(), bool)

    def test_list_devices_empty_without_sdk(self, monkeypatch):
        monkeypatch.setattr(
            "apps.cameras.adapters.zed2i._try_import_pyzed",
            lambda: None,
        )
        assert Zed2iCameraAdapter.list_devices() == []

    def test_open_without_sdk_raises(self, monkeypatch):
        monkeypatch.setattr(
            "apps.cameras.adapters.zed2i._try_import_pyzed",
            lambda: None,
        )
        adapter = Zed2iCameraAdapter()
        with pytest.raises(SdkUnavailableError):
            adapter.open_camera()


# ---------------------------------------------------------------------------
# CameraManager
# ---------------------------------------------------------------------------
class TestCameraManager:
    def test_singleton(self):
        a = CameraManager.instance()
        b = CameraManager.instance()
        assert a is b

    def test_open_reuses_adapter(self):
        mgr = CameraManager()  # local instance для теста — не глобальный singleton
        a1 = mgr.open("mock", "mgr-test-1")
        a2 = mgr.open("mock", "mgr-test-1")
        try:
            assert a1 is a2
        finally:
            mgr.close("mock", "mgr-test-1")

    def test_acquire_lock(self):
        mgr = CameraManager()
        try:
            with mgr.acquire("mock", "mgr-test-2") as adapter:
                frame = adapter.capture_rgb()
                assert frame.is_mock
        finally:
            mgr.close("mock", "mgr-test-2")

    def test_unknown_kind_raises(self):
        mgr = CameraManager()
        with pytest.raises(NotSupportedError):
            mgr.open("nonexistent_kind", "x")

    def test_get_adapter_class(self):
        assert get_adapter_class("mock") is MockCameraAdapter
        assert get_adapter_class("zed_2i") is Zed2iCameraAdapter
        assert get_adapter_class("realsense_d435") is RealSenseD435CameraAdapter


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------
class TestDiscovery:
    def test_list_all_devices_returns_mock(self, settings):
        settings.CAMERA_AGENT_ALLOW_MOCK = True
        devices = list_all_devices(include_mock=True)
        assert any(d["kind"] == "mock" for d in devices)

    def test_list_all_devices_exclude_mock(self):
        devices = list_all_devices(include_mock=False)
        assert not any(d["kind"] == "mock" for d in devices)
