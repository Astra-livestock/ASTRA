"""scripts/check_release_lag.py — отставание от патч-выпусков (T-16, F-013 аудита).

Сеть не используется: ответы PyPI и Docker Hub подменяются.
"""
import importlib.util
import io
import json
from pathlib import Path

import pytest
from django.conf import settings

ROOT = Path(settings.BASE_DIR)
_spec = importlib.util.spec_from_file_location("check_release_lag", ROOT / "scripts" / "check_release_lag.py")
lag = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lag)

OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64


class _Resp(io.BytesIO):
    def __init__(self, body=b"", headers=None):
        super().__init__(body)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_open(releases, digests):
    def fake(url, headers=None, method="GET"):
        if url.startswith("https://pypi.org/"):
            return _Resp(json.dumps({"releases": {v: [{}] for v in releases} | {"9.9.9": []}}).encode())
        if url.startswith("https://auth.docker.io/"):
            return _Resp(json.dumps({"token": "t"}).encode())
        assert headers["Authorization"] == "Bearer t" and method == "HEAD"
        name = url.split("/v2/")[1].split("/manifests/")[0]
        return _Resp(headers={"Docker-Content-Digest": digests[name]})
    return fake


@pytest.fixture
def project(tmp_path):
    (tmp_path / "requirements.txt").write_text("Django==5.2.18\nredis==5.0\n", encoding="utf-8")
    (tmp_path / "docker-compose.yml").write_text(
        f"image: ${{NGINX_IMAGE:-nginx:1.30-alpine@{OLD}}}\nimage: chrislusf/seaweedfs:3.80@{OLD}\n", encoding="utf-8")
    (tmp_path / "Dockerfile").write_text(f"FROM python:3.12-slim@{OLD} AS base\n", encoding="utf-8")
    return tmp_path


def test_reports_lag(monkeypatch, project, capsys):
    monkeypatch.setattr(lag, "_open", _fake_open(
        ["5.2.18", "5.2.19", "5.2.20rc1", "6.0.3"],
        {"library/nginx": NEW, "chrislusf/seaweedfs": OLD, "library/python": OLD},
    ))
    assert lag.main(project) == 1
    out = capsys.readouterr().out
    assert "Django 5.2.18 -> 5.2.19" in out  # ветка 5.2; 6.0 и пред-выпуски не в счёт
    assert "nginx:1.30-alpine" in out
    assert "seaweedfs" not in out and "python" not in out


def test_up_to_date(monkeypatch, project, capsys):
    monkeypatch.setattr(lag, "_open", _fake_open(
        ["5.2.17", "5.2.18"], {"library/nginx": OLD, "chrislusf/seaweedfs": OLD, "library/python": OLD}))
    assert lag.main(project) == 0
    assert "актуальны" in capsys.readouterr().out


def test_repository_pins_are_parsed():
    found = {(r, t) for f in lag.IMAGE_FILES for r, t, _ in lag.PINNED_IMAGE.findall((ROOT / f).read_text(encoding="utf-8"))}
    assert {("postgres", "17-alpine"), ("nginx", "1.30-alpine"), ("redis", "7-alpine"), ("python", "3.12-slim")} <= found
    assert not any(r.startswith("-") for r, _ in found)
