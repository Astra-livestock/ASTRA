"""System snapshot: окружение + CPU/RAM/GPU + версии ML/CV-библиотек + сводка ModelVersion.

Использует только лёгкие зависимости (psutil, опционально pynvml). Все импорты
тяжёлых ML-библиотек защищены try/except — функция должна работать на машине
без torch / ultralytics / supervision и т.п.

ВАЖНО (диагностика после переноса ПК). Snapshot отражает окружение ПРОЦЕССА,
который его собирает. Если приложение работает в Docker/контейнере, то CPU/RAM/GPU
относятся к контейнеру (на Windows — к виртуальной машине WSL2), а НЕ к физическому
хосту. См. поле ``environment.in_container``. Чтобы увидеть железо самого хоста,
запускайте ``python manage.py cv_hardware_report`` непосредственно на хосте.

Безопасность: snapshot НЕ содержит hostname, имя пользователя ОС, абсолютные пути,
переменные окружения или секреты — только обобщённые сведения об ОС/Python/железе.
"""
from __future__ import annotations

import contextlib
import datetime
import importlib
import os
import platform
from collections.abc import Callable
from typing import Any

import psutil
from django.utils.translation import gettext

# Версия схемы snapshot — растёт при изменении набора ключей. Помогает UI/API и тестам
# понимать, что структура была расширена (1 — исходная, 2 — добавлены environment/
# collected_at/source и обогащённые torch/gpu).
SNAPSHOT_SCHEMA_VERSION = 2


def _safe_call(fn: Callable[[], Any]) -> Any:
    """Выполнить callable, вернуть None при любой ошибке (для platform.* и т.п.)."""
    try:
        return fn()
    except Exception:  # noqa: BLE001 — намеренно широкое: probe не должен ронять snapshot
        return None


def _safe_section(fn: Callable[[], dict[str, Any]], default: dict[str, Any]) -> dict[str, Any]:
    """Выполнить сборщик секции; при ошибке вернуть default + честный флаг error.

    Гарантирует, что падение одной пробы (например, БД недоступна или сломан драйвер)
    не роняет весь snapshot — секция деградирует с понятным статусом.
    """
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001
        out = dict(default)
        out["error"] = type(exc).__name__
        return out


def _now_iso() -> str:
    """Метка времени сбора snapshot (UTC ISO-8601). Не зависит жёстко от Django."""
    try:
        from django.utils import timezone

        return timezone.now().isoformat()
    except Exception:  # noqa: BLE001
        return datetime.datetime.now(datetime.UTC).isoformat()


def _safe_version(module_name: str) -> str | None:
    """Импортировать модуль и вернуть его __version__, иначе None.

    Никогда не падает: если модуль отсутствует или не имеет атрибута версии —
    возвращает None.
    """
    try:
        mod = importlib.import_module(module_name)
    except Exception:  # noqa: BLE001 — намеренно широкое исключение для опц. библиотек
        return None
    return getattr(mod, "__version__", None) or getattr(mod, "VERSION", None)


def _read_proc_cgroup() -> str | None:
    """Содержимое /proc/1/cgroup или None (на Windows/без procfs). Вынесено для тестов."""
    try:
        with open("/proc/1/cgroup", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except Exception:  # noqa: BLE001 — на Windows/без procfs файла нет, это норма
        return None


def _detect_container() -> dict[str, Any]:
    """Best-effort определение запуска внутри контейнера. Без утечки путей/имён.

    Сигналы: файл /.dockerenv, маркеры docker/kubepods/containerd/lxc в /proc/1/cgroup,
    переменная окружения `container`. На Windows-хосте (вне Docker) вернёт in_container=False.
    """
    in_container = False
    indicators: list[str] = []

    if _safe_call(lambda: os.path.exists("/.dockerenv")):
        in_container = True
        indicators.append("dockerenv")

    cgroup = _read_proc_cgroup()
    if cgroup and any(tok in cgroup for tok in ("docker", "kubepods", "containerd", "lxc")):
        in_container = True
        indicators.append("cgroup")

    if os.environ.get("container"):
        in_container = True
        indicators.append("env")

    return {"in_container": in_container, "indicators": indicators}


def _environment_snapshot() -> dict[str, Any]:
    """ОС / Python / архитектура / контейнер.

    БЕЗ hostname, имени пользователя ОС, путей, env-переменных и секретов —
    только обобщённые сведения, безопасные для показа администратору тенанта.
    """
    release = _safe_call(platform.release) or ""
    is_wsl = "microsoft" in str(release).lower()
    container = _detect_container()

    note: str | None = None
    if container["in_container"]:
        suffix = gettext(" (виртуальная машина WSL2)") if is_wsl else ""
        note = (
            gettext('Показатели CPU/RAM/GPU относятся к контейнеру{suffix}, а не к физическому хосту. Чтобы увидеть железо хоста, запустите `manage.py cv_hardware_report` непосредственно на хосте.').format(suffix=suffix)
        )
    elif is_wsl:
        note = gettext("Окружение WSL2: показатели могут отличаться от физического хоста.")

    return {
        "os": _safe_call(platform.system),
        "os_release": (str(release) or None),
        "architecture": _safe_call(platform.machine),
        "python_version": _safe_call(platform.python_version),
        "python_implementation": _safe_call(platform.python_implementation),
        "in_container": container["in_container"],
        "container_indicators": container["indicators"],
        "is_wsl": is_wsl,
        "note": note,
    }


def _cpu_snapshot() -> dict[str, Any]:
    """CPU и RAM через psutil. interval=None → неблокирующий вызов."""
    vm = psutil.virtual_memory()
    return {
        "cpu_count_logical": psutil.cpu_count(logical=True),
        "cpu_count_physical": psutil.cpu_count(logical=False),
        "cpu_percent": psutil.cpu_percent(interval=None),
        "ram_total_mb": round(vm.total / 1024 / 1024, 1),
        "ram_used_mb": round(vm.used / 1024 / 1024, 1),
        "ram_percent": vm.percent,
    }


def _gpu_snapshot() -> dict[str, Any]:
    """GPU через pynvml. Если карты нет / драйвер не загружен — {available: False}.

    Поле ``status`` классифицирует причину (machine-readable):
      * ``available``        — GPU найден;
      * ``no_library``       — pynvml/nvidia-ml-py не установлен;
      * ``no_driver_or_gpu`` — нет NVIDIA-GPU/драйвера или GPU не проброшен в контейнер;
      * ``query_error``      — ошибка запроса к уже инициализированному NVML.
    """
    try:
        import pynvml
    except Exception:  # noqa: BLE001
        return {
            "available": False,
            "status": "no_library",
            "reason": gettext("NVIDIA-библиотека (pynvml/nvidia-ml-py) не установлена"),
        }

    try:
        pynvml.nvmlInit()
    except Exception as exc:  # noqa: BLE001
        return {
            "available": False,
            "status": "no_driver_or_gpu",
            "reason": (
                gettext('NVML недоступен ({type}): нет NVIDIA-GPU/драйвера либо GPU не проброшен в контейнер').format(type=type(exc).__name__)
            ),
        }

    try:
        count = pynvml.nvmlDeviceGetCount()
        devices = []
        for i in range(count):
            h = pynvml.nvmlDeviceGetHandleByIndex(i)
            mem = pynvml.nvmlDeviceGetMemoryInfo(h)
            util = pynvml.nvmlDeviceGetUtilizationRates(h)
            try:
                temp = pynvml.nvmlDeviceGetTemperature(h, pynvml.NVML_TEMPERATURE_GPU)
            except Exception:  # noqa: BLE001
                temp = None
            name = pynvml.nvmlDeviceGetName(h)
            if isinstance(name, bytes):
                name = name.decode("utf-8", errors="replace")
            devices.append(
                {
                    "index": i,
                    "name": name,
                    "memory_total_mb": round(mem.total / 1024 / 1024, 1),
                    "memory_used_mb": round(mem.used / 1024 / 1024, 1),
                    "utilization_pct": util.gpu,
                    "memory_utilization_pct": util.memory,
                    "temperature_c": temp,
                }
            )
        if count > 0:
            return {"available": True, "status": "available", "count": count, "devices": devices}
        return {
            "available": False,
            "status": "no_driver_or_gpu",
            "count": 0,
            "devices": [],
            "reason": gettext("NVML инициализирован, но ни одного GPU не обнаружено"),
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "available": False,
            "status": "query_error",
            "reason": gettext('Ошибка запроса GPU: {type}').format(type=type(exc).__name__),
        }
    finally:
        with contextlib.suppress(Exception):  # noqa: BLE001
            pynvml.nvmlShutdown()
def _torch_snapshot() -> dict[str, Any]:
    """Версия torch + сборка (cpu/cuda) + наличие CUDA. torch не обязателен."""
    try:
        import torch
    except Exception:  # noqa: BLE001
        return {"installed": False}

    version = getattr(torch, "__version__", None)
    cuda_build = _safe_call(lambda: getattr(getattr(torch, "version", None), "cuda", None))
    # CPU-сборка: суффикс +cpu в версии или отсутствие cuda-тега у сборки.
    is_cpu_build = bool((version or "").endswith("+cpu") or not cuda_build)

    info: dict[str, Any] = {
        "installed": True,
        "version": version,
        "build": "cpu" if is_cpu_build else "cuda",
        "cuda_build": cuda_build,  # версия CUDA, под которую СОБРАН torch (None у CPU-сборки)
        "cuda_available": False,
        "cuda_device_count": 0,
        "cudnn_version": None,
        "torchvision_version": _safe_version("torchvision"),
    }

    with contextlib.suppress(Exception):  # noqa: BLE001
        info["cuda_available"] = bool(torch.cuda.is_available())
        if info["cuda_available"]:
            info["cuda_device_count"] = int(torch.cuda.device_count())
    if info["cuda_available"]:
        info["cudnn_version"] = _safe_call(lambda: torch.backends.cudnn.version())

    info["device_recommended"] = "cuda" if info["cuda_available"] else "cpu"

    if is_cpu_build:
        info["note"] = (
            gettext("PyTorch установлен в CPU-сборке (+cpu): ускорение через CUDA недоступно "
            "даже при наличии GPU. Для GPU нужна CUDA-сборка torch.")
        )
    return info


def _onnx_snapshot() -> dict[str, Any]:
    try:
        import onnxruntime
    except Exception:  # noqa: BLE001
        return {"installed": False}
    providers = []
    with contextlib.suppress(Exception):  # noqa: BLE001
        providers = list(onnxruntime.get_available_providers())
    return {
        "installed": True,
        "version": getattr(onnxruntime, "__version__", None),
        "providers": providers,
    }


def _libraries_snapshot() -> dict[str, Any]:
    """Версии ключевых ML/CV-библиотек (None — если не установлена)."""
    return {
        "numpy": _safe_version("numpy"),
        "opencv": _safe_version("cv2"),
        "supervision": _safe_version("supervision"),
        "ultralytics": _safe_version("ultralytics"),
        "torchmetrics": _safe_version("torchmetrics"),
        "sklearn": _safe_version("sklearn"),
        "pycocotools": _safe_version("pycocotools"),
        "albumentations": _safe_version("albumentations"),
        "pandas": _safe_version("pandas"),
        "matplotlib": _safe_version("matplotlib"),
        "seaborn": _safe_version("seaborn"),
        "plotly": _safe_version("plotly"),
        "mlflow": _safe_version("mlflow"),
        "fiftyone": _safe_version("fiftyone"),
    }


def _model_versions_snapshot() -> dict[str, Any]:
    """Сводка по cv.ModelVersion: количество по статусам и задачам."""
    from apps.cv.models import ModelVersion  # импорт внутри: избегаем циклов

    total = ModelVersion.objects.count()
    by_status: dict[str, int] = {}
    by_task: dict[str, int] = {}
    for status_value, _ in ModelVersion._meta.get_field("status").choices or ():
        by_status[status_value] = ModelVersion.objects.filter(status=status_value).count()
    for task_value, _ in ModelVersion._meta.get_field("task").choices or ():
        by_task[task_value] = ModelVersion.objects.filter(task=task_value).count()
    return {
        "total": total,
        "by_status": by_status,
        "by_task": by_task,
        "baseline_count": ModelVersion.objects.filter(is_baseline=True).count(),
    }


def get_system_snapshot() -> dict[str, Any]:
    """Полный snapshot для дашборда лаборатории.

    Всегда live (без кэша/persist): данные пересчитываются на каждый вызов, поэтому
    после смены окружения значения актуальны для ТЕКУЩЕГО процесса. Каждая секция
    собирается изолированно — падение одной не роняет весь snapshot.
    """
    env = _safe_section(_environment_snapshot, {"in_container": False})
    gpu = _safe_section(
        _gpu_snapshot,
        {"available": False, "status": "error", "reason": gettext("сбор GPU-инфо не удался")},
    )
    # Если GPU не виден и мы в контейнере — подсказываем причину (passthrough/CUDA-сборка).
    if not gpu.get("available") and env.get("in_container") and "note" not in gpu:
        gpu["note"] = (
            gettext("GPU не виден внутри контейнера. Для доступа нужны NVIDIA Container Toolkit "
            "(GPU passthrough) и CUDA-сборка torch.")
        )

    return {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "collected_at": _now_iso(),
        "source": "live",
        "environment": env,
        "cpu": _safe_section(_cpu_snapshot, {}),
        "gpu": gpu,
        "torch": _safe_section(_torch_snapshot, {"installed": False}),
        "onnxruntime": _safe_section(_onnx_snapshot, {"installed": False}),
        "libraries": _safe_section(_libraries_snapshot, {}),
        "model_versions": _safe_section(
            _model_versions_snapshot,
            {"total": 0, "by_status": {}, "by_task": {}, "baseline_count": 0},
        ),
    }
