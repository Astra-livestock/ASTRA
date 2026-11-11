"""SEC-005 — allowlist схем источника RTSP-адаптера (CWE-918 / SSRF-hardening).

cv2+FFMPEG умеет открывать file://, pipe:, concat:, data: и пр. Адаптер должен
пропускать только сетевые камера-схемы, иначе оператор камеры мог бы нацелить
backend на локальные файлы или внутренние адреса.
"""
import pytest

from apps.cameras.adapters.base import CameraError
from apps.cameras.adapters.rtsp import _validate_source_url


class TestRtspUrlScheme:
    @pytest.mark.parametrize("url", [
        "rtsp://user:pass@10.0.0.5:554/Streaming/Channels/101",
        "rtsps://cam.local:322/stream",
        "rtspt://cam.local/stream",
        "http://cam.local/mjpeg",
        "https://cam.local/mjpeg",
    ])
    def test_allowed_schemes_pass(self, url):
        _validate_source_url(url)  # не должно бросать

    @pytest.mark.parametrize("url", [
        "file:///etc/passwd",
        "pipe:0",
        "concat:/etc/passwd|/etc/shadow",
        "data:text/plain;base64,AAAA",
        "gopher://internal:70/",
        "",  # пустая схема
    ])
    def test_dangerous_schemes_rejected(self, url):
        with pytest.raises(CameraError):
            _validate_source_url(url)
