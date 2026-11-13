"""
camera_agent: настоящий HTTP-сервер на свободном порту с mock-камерой —
токен, discovery, открытие/закрытие, снимки RGB/глубины/облака и ошибки;
плюс запуск команды (сервер и сигналы подменены).
"""
import json
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.server import HTTPServer
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core.management import call_command

from apps.cameras.adapters import CameraError, NotSupportedError, SdkUnavailableError
from apps.cameras.management.commands import camera_agent as agent

TOKEN = "agent-test-token"


@pytest.fixture(scope="module")
def base_url():
    server = HTTPServer(("127.0.0.1", 0), agent._Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    with mock.patch.object(agent, "_token", TOKEN):
        yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    agent._manager.close_all()


def call(base_url, path, method="GET", token=TOKEN, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base_url + path, data=data, method=method)
    if token:
        req.add_header("X-Agent-Token", token)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


@contextmanager
def adapter_returning(frame=None, error=None):
    adapter = mock.Mock()
    for name in ("capture_rgb", "capture_depth", "capture_point_cloud_raw"):
        getattr(adapter, name).return_value = frame
        if error:
            getattr(adapter, name).side_effect = error

    @contextmanager
    def acquire(**kw):
        yield adapter

    with mock.patch.object(agent._manager, "acquire", acquire):
        yield adapter


class TestHttp:
    def test_health_auth_discovery(self, base_url):
        assert call(base_url, "/healthz", token="")[0] == 200
        assert call(base_url, "/discovery", token="wrong")[0] == 401
        assert call(base_url, "/discovery", method="POST", token="")[0] == 401
        status, body = call(base_url, "/discovery")
        assert status == 200 and "devices" in body
        assert call(base_url, "/unknown")[0] == 404
        with mock.patch.object(agent, "_token", ""):
            assert call(base_url, "/discovery")[0] == 401

    def test_open_capture_close_mock_camera(self, base_url):
        status, body = call(base_url, "/cameras/mock/agent-1/open", "POST", body={"fps": 5})
        assert status == 200 and body["is_open"]
        for action, key in (("rgb", "png_base64"), ("depth", "npy_base64"), ("point_cloud_raw", "ply_base64")):
            status, body = call(base_url, f"/cameras/mock/agent-1/capture/{action}", "POST")
            assert status == 200 and body[key], action
        assert call(base_url, "/cameras/mock/agent-1/capture/thermal", "POST")[0] == 400
        assert call(base_url, "/cameras/mock/agent-1/close", "POST")[0] == 200
        assert call(base_url, "/cameras/mock", "POST")[0] == 404

    def test_empty_frames(self, base_url):
        empty = SimpleNamespace(rgb=None, depth=None, point_cloud=None)
        with adapter_returning(empty):
            for action in ("rgb", "depth", "point_cloud_raw"):
                assert call(base_url, f"/cameras/mock/x/capture/{action}", "POST")[0] == 500

    @pytest.mark.parametrize("error,code", [
        (SdkUnavailableError("no sdk"), 503), (NotSupportedError("no depth"), 400),
        (CameraError("lost"), 500), (RuntimeError("bug"), 500),
    ])
    def test_errors(self, base_url, error, code):
        with adapter_returning(error=error):
            assert call(base_url, "/cameras/mock/x/capture/rgb", "POST")[0] == code


class TestReadBody:
    def handler(self, length, raw):
        return SimpleNamespace(headers={"Content-Length": str(length)},
                               rfile=SimpleNamespace(read=lambda n: raw))

    def test_variants(self):
        assert agent._read_body(self.handler(0, b"")) == {}
        assert agent._read_body(self.handler(5, b"")) == {}
        assert agent._read_body(self.handler(5, b"{bad")) == {}
        assert agent._read_body(self.handler(7, b'{"a":1}')) == {"a": 1}


class TestCommand:
    def test_requires_token(self, settings):
        settings.CAMERA_AGENT_TOKEN = ""
        with pytest.raises(SystemExit):
            call_command("camera_agent")

    def test_serves_until_signal(self, settings):
        settings.CAMERA_AGENT_TOKEN = TOKEN
        handlers = {}

        class FakeServer:
            def __init__(self, addr, handler):
                self.addr = addr
                self.shutdown = mock.Mock()

            def serve_forever(self):
                handlers[agent.signal.SIGINT]()

        with mock.patch.object(agent, "HTTPServer", FakeServer), \
                mock.patch.object(agent.signal, "signal", side_effect=lambda s, h: handlers.__setitem__(s, h)), \
                mock.patch.object(agent._manager, "close_all") as close_all, \
                mock.patch.object(agent, "_token", ""):
            call_command("camera_agent", "--mock-only", "--port", "0")
        assert close_all.call_count == 2
