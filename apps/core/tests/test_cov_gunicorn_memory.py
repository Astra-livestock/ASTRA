"""Воркеры gunicorn помещаются в лимит памяти web (T-18, F-016 аудита).

Воркер после нагрузки занимает 120-135 МиБ. Число воркеров по умолчанию и
значения из .env.example должны оставлять не меньше 30 % лимита свободными.
"""
import importlib
import re
from pathlib import Path

from django.conf import settings

ROOT = Path(settings.BASE_DIR)
WORKER_MIB = 135


def _mib(value: str) -> int:
    num, unit = re.fullmatch(r"(\d+)([mg])", value.lower()).groups()
    return int(num) * (1024 if unit == "g" else 1)


def test_default_workers_capped(monkeypatch):
    monkeypatch.delenv("GUNICORN_WORKERS", raising=False)
    monkeypatch.setattr("multiprocessing.cpu_count", lambda: 64)
    conf = importlib.reload(importlib.import_module("config.gunicorn_conf"))
    assert conf.workers == 4
    monkeypatch.setenv("GUNICORN_WORKERS", "6")
    assert importlib.reload(conf).workers == 6


def test_env_example_workers_fit_memory_limit():
    env = dict(re.findall(r"^(\w+)=(.*)$", (ROOT / ".env.example").read_text(encoding="utf-8"), re.M))
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    default_limit = re.search(r"\$\{WEB_MEMORY_LIMIT:-(\w+)\}", compose).group(1)
    assert env["WEB_MEMORY_LIMIT"] == default_limit
    assert int(env["GUNICORN_WORKERS"]) * WORKER_MIB <= 0.7 * _mib(env["WEB_MEMORY_LIMIT"])
    assert 8 * WORKER_MIB <= 0.7 * _mib("1600m")  # пример из DEPLOYMENT
