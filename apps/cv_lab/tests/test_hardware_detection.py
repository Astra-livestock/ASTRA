"""Regression-тесты диагностики железа CV Laboratory (баг: после переноса ПК).

Покрывают то, чего раньше не было:
  * environment (OS/Python/arch/контейнер) и отсутствие утечки приватных данных;
  * корректную деградацию без GPU / без torch / без CUDA;
  * CPU-only vs CUDA-сборку torch;
  * мок GPU (pynvml) и мок CUDA (torch);
  * always-live (нет кэша) — повторный вызов отражает смену окружения;
  * collected_at / source;
  * устойчивость к падению под-пробы;
  * management-команду cv_hardware_report.

Все «тяжёлые» зависимости подменяются фейками через sys.modules — тесты НЕ требуют
реального GPU/torch и проходят в CI на CPU-only.
"""
from __future__ import annotations

import io
import json
import sys
import types

import pytest
from django.core.management import call_command

from apps.cv_lab.services import system_info
from apps.cv_lab.services.system_info import (
    _environment_snapshot,
    _gpu_snapshot,
    _torch_snapshot,
    get_system_snapshot,
)

pytestmark = pytest.mark.django_db


# --------------------------------------------------------------------------- #
# Фейки тяжёлых модулей
# --------------------------------------------------------------------------- #
def _fake_torch(*, version: str, cuda_tag, cuda_available: bool, device_count: int = 0):
    m = types.ModuleType("torch")
    m.__version__ = version
    m.version = types.SimpleNamespace(cuda=cuda_tag)
    m.cuda = types.SimpleNamespace(
        is_available=lambda: cuda_available,
        device_count=lambda: device_count,
    )
    m.backends = types.SimpleNamespace(
        cudnn=types.SimpleNamespace(version=lambda: 90100)
    )
    return m


def _fake_pynvml(*, count: int = 1):
    m = types.ModuleType("pynvml")
    m.NVML_TEMPERATURE_GPU = 0
    m.nvmlInit = lambda: None
    m.nvmlShutdown = lambda: None
    m.nvmlDeviceGetCount = lambda: count
    m.nvmlDeviceGetHandleByIndex = lambda i: i
    m.nvmlDeviceGetMemoryInfo = lambda h: types.SimpleNamespace(
        total=8 * 1024 * 1024 * 1024, used=1 * 1024 * 1024 * 1024
    )
    m.nvmlDeviceGetUtilizationRates = lambda h: types.SimpleNamespace(gpu=42, memory=11)
    m.nvmlDeviceGetTemperature = lambda h, t: 55
    m.nvmlDeviceGetName = lambda h: b"FAKE GPU 9000"
    return m


# --------------------------------------------------------------------------- #
# environment + безопасность (нет утечки приватных данных)
# --------------------------------------------------------------------------- #
def test_environment_has_expected_keys():
    env = _environment_snapshot()
    for key in ("os", "os_release", "architecture", "python_version", "in_container", "is_wsl"):
        assert key in env, f"missing env key {key}"
    assert isinstance(env["in_container"], bool)


def test_snapshot_does_not_leak_sensitive_data():
    """Не раскрываем hostname/username/пути/секреты — только обобщённое окружение."""
    snap = get_system_snapshot()
    env = snap["environment"]
    for bad_key in ("hostname", "node", "fqdn", "username", "user", "home", "mac_address", "env"):
        assert bad_key not in env, f"environment must not expose {bad_key}"
    blob = json.dumps(snap, default=str)
    for bad in ("C:\\", "/home/", "/Users/", "/root/", "AppData"):
        assert bad not in blob, f"snapshot leaks path-like substring: {bad}"


def test_container_detected_via_dockerenv(monkeypatch):
    monkeypatch.setattr(system_info.os.path, "exists", lambda p: p == "/.dockerenv")
    monkeypatch.setattr(system_info, "_read_proc_cgroup", lambda: None)
    monkeypatch.delenv("container", raising=False)
    env = _environment_snapshot()
    assert env["in_container"] is True
    assert "dockerenv" in env["container_indicators"]
    assert env["note"] and "контейнер" in env["note"]


def test_container_detected_via_cgroup(monkeypatch):
    monkeypatch.setattr(system_info.os.path, "exists", lambda p: False)
    monkeypatch.setattr(system_info, "_read_proc_cgroup", lambda: "0::/docker/abc123")
    monkeypatch.delenv("container", raising=False)
    env = _environment_snapshot()
    assert env["in_container"] is True
    assert "cgroup" in env["container_indicators"]


def test_host_mode_when_no_container_signals(monkeypatch):
    monkeypatch.setattr(system_info.os.path, "exists", lambda p: False)
    monkeypatch.setattr(system_info, "_read_proc_cgroup", lambda: None)
    monkeypatch.delenv("container", raising=False)
    env = _environment_snapshot()
    assert env["in_container"] is False
    assert env["container_indicators"] == []


# --------------------------------------------------------------------------- #
# torch: отсутствует / CPU-only / CUDA
# --------------------------------------------------------------------------- #
def test_torch_unavailable(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", None)  # import torch → ImportError
    info = _torch_snapshot()
    assert info == {"installed": False}


def test_torch_cpu_only_build(monkeypatch):
    monkeypatch.setitem(
        sys.modules, "torch",
        _fake_torch(version="2.5.1+cpu", cuda_tag=None, cuda_available=False),
    )
    info = _torch_snapshot()
    assert info["installed"] is True
    assert info["build"] == "cpu"
    assert info["cuda_available"] is False
    assert info["cuda_build"] is None
    assert info["device_recommended"] == "cpu"
    assert "CPU-сборк" in info["note"]


def test_torch_cuda_build(monkeypatch):
    monkeypatch.setitem(
        sys.modules, "torch",
        _fake_torch(version="2.5.1+cu121", cuda_tag="12.1", cuda_available=True, device_count=2),
    )
    info = _torch_snapshot()
    assert info["build"] == "cuda"
    assert info["cuda_available"] is True
    assert info["cuda_device_count"] == 2
    assert info["cuda_build"] == "12.1"
    assert info["cudnn_version"] == 90100
    assert info["device_recommended"] == "cuda"
    assert "note" not in info  # для CUDA-сборки предупреждения нет


# --------------------------------------------------------------------------- #
# GPU: доступен / нет библиотеки / нет драйвера
# --------------------------------------------------------------------------- #
def test_gpu_available_mock(monkeypatch):
    monkeypatch.setitem(sys.modules, "pynvml", _fake_pynvml(count=1))
    info = _gpu_snapshot()
    assert info["available"] is True
    assert info["status"] == "available"
    assert info["count"] == 1
    dev = info["devices"][0]
    assert dev["name"] == "FAKE GPU 9000"
    assert dev["memory_total_mb"] == pytest.approx(8192, abs=1)


def test_gpu_no_library(monkeypatch):
    monkeypatch.setitem(sys.modules, "pynvml", None)  # import pynvml → ImportError
    info = _gpu_snapshot()
    assert info["available"] is False
    assert info["status"] == "no_library"
    assert "reason" in info


def test_gpu_no_driver(monkeypatch):
    m = types.ModuleType("pynvml")

    def _boom():
        raise RuntimeError("NVMLError_LibraryNotFound")

    m.nvmlInit = _boom
    monkeypatch.setitem(sys.modules, "pynvml", m)
    info = _gpu_snapshot()
    assert info["available"] is False
    assert info["status"] == "no_driver_or_gpu"


# --------------------------------------------------------------------------- #
# Полный snapshot: ключи, источник, время, контейнерная подсказка для GPU
# --------------------------------------------------------------------------- #
def test_full_snapshot_new_keys():
    snap = get_system_snapshot()
    for key in ("schema_version", "collected_at", "source", "environment",
                "cpu", "gpu", "torch", "onnxruntime", "libraries", "model_versions"):
        assert key in snap, f"missing {key}"
    assert snap["source"] == "live"
    # collected_at — ISO-8601, парсится
    from datetime import datetime
    datetime.fromisoformat(snap["collected_at"].replace("Z", "+00:00"))


def test_gpu_gets_container_hint_when_unavailable(monkeypatch):
    monkeypatch.setattr(system_info, "_environment_snapshot",
                        lambda: {"in_container": True, "is_wsl": True, "note": "x"})
    monkeypatch.setattr(system_info, "_gpu_snapshot",
                        lambda: {"available": False, "status": "no_library", "reason": "нет"})
    snap = get_system_snapshot()
    assert snap["gpu"]["available"] is False
    assert "note" in snap["gpu"]
    assert "контейнер" in snap["gpu"]["note"]


# --------------------------------------------------------------------------- #
# Always-live: нет кэша — повторный вызов отражает смену окружения
# --------------------------------------------------------------------------- #
def test_snapshot_is_always_live_not_cached(monkeypatch):
    calls = {"n": 0}

    def fake_cpu():
        calls["n"] += 1
        return {"ram_total_mb": 1000.0 * calls["n"]}

    monkeypatch.setattr(system_info, "_cpu_snapshot", fake_cpu)
    first = get_system_snapshot()["cpu"]["ram_total_mb"]
    second = get_system_snapshot()["cpu"]["ram_total_mb"]
    assert first != second, "snapshot закеширован — должен быть live на каждый вызов"


# --------------------------------------------------------------------------- #
# Устойчивость: падение под-пробы не роняет весь snapshot
# --------------------------------------------------------------------------- #
def test_subprobe_exception_is_isolated(monkeypatch):
    def boom():
        raise RuntimeError("probe crashed")

    monkeypatch.setattr(system_info, "_cpu_snapshot", boom)
    snap = get_system_snapshot()  # не должен бросить
    assert "error" in snap["cpu"]
    # остальные секции живы
    assert "environment" in snap and "libraries" in snap


# --------------------------------------------------------------------------- #
# Management-команда (host/контейнер)
# --------------------------------------------------------------------------- #
def test_cv_hardware_report_json():
    out = io.StringIO()
    call_command("cv_hardware_report", "--json", stdout=out)
    data = json.loads(out.getvalue())
    assert data["source"] == "live"
    assert "environment" in data and "collected_at" in data
    assert "in_container" in data["environment"]


def test_cv_hardware_report_table():
    out = io.StringIO()
    call_command("cv_hardware_report", stdout=out)
    text = out.getvalue()
    assert "диагностика окружения" in text
    assert "[Окружение]" in text
    assert "[GPU]" in text
