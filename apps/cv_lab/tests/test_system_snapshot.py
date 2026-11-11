"""Unit-тесты services/system_info.py.

Не падает на CPU-only машинах (pynvml отсутствует или nvmlInit() кидает) —
это нормальное состояние. Также не падает если опциональные ML-библиотеки
не установлены (sklearn, torchmetrics, supervision и т.д.).
"""
from __future__ import annotations

import pytest

from apps.cv_lab.services.system_info import (
    _cpu_snapshot,
    _gpu_snapshot,
    _safe_version,
    get_system_snapshot,
)

pytestmark = pytest.mark.django_db


def test_safe_version_missing_returns_none():
    assert _safe_version("definitely_not_a_real_module_xyz_12345") is None


def test_safe_version_known_module():
    # numpy всегда установлен — есть в requirements.txt.
    v = _safe_version("numpy")
    assert v is not None
    assert isinstance(v, str)


def test_cpu_snapshot_fields():
    snap = _cpu_snapshot()
    assert "cpu_count_logical" in snap
    assert "ram_total_mb" in snap
    assert snap["ram_total_mb"] > 0
    assert 0 <= snap["ram_percent"] <= 100


def test_gpu_snapshot_gracefully_degrades():
    """Если pynvml не установлен или GPU нет — функция возвращает {available: False}."""
    snap = _gpu_snapshot()
    assert "available" in snap
    if not snap["available"]:
        assert "reason" in snap


def test_full_snapshot_structure():
    """Полный snapshot всегда содержит требуемые ключи и не падает."""
    snap = get_system_snapshot()
    assert "cpu" in snap
    assert "gpu" in snap
    assert "torch" in snap
    assert "onnxruntime" in snap
    assert "libraries" in snap
    assert "model_versions" in snap

    # ModelVersion query — должны быть числа.
    mv = snap["model_versions"]
    assert isinstance(mv["total"], int)
    assert isinstance(mv["by_status"], dict)
    assert isinstance(mv["by_task"], dict)
    assert mv["total"] >= 0


def test_libraries_keys_present():
    """В словаре библиотек должны быть фиксированные ключи (None если не установлено)."""
    snap = get_system_snapshot()
    expected = {
        "numpy", "opencv", "supervision", "ultralytics", "torchmetrics",
        "sklearn", "pycocotools", "albumentations", "pandas",
        "matplotlib", "seaborn", "plotly", "mlflow", "fiftyone",
    }
    assert expected.issubset(snap["libraries"].keys())
    # numpy всегда установлен
    assert snap["libraries"]["numpy"] is not None
    assert snap["libraries"]["opencv"] is not None  # opencv-headless в requirements


def test_snapshot_has_environment_source_and_timestamp():
    """Расширенные поля (фикс бага hardware detection): environment/source/collected_at."""
    snap = get_system_snapshot()
    assert snap["source"] == "live"
    assert "collected_at" in snap
    assert "environment" in snap
    assert "in_container" in snap["environment"]
    assert "schema_version" in snap
