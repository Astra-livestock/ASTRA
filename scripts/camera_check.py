#!/usr/bin/env python3
"""
Camera diagnostics — проверка SDK, discovery, и health всех типов камер.

Запуск:
    python scripts/camera_check.py
    python scripts/camera_check.py --kind realsense_d435
    python scripts/camera_check.py --include-mock=0
    python scripts/camera_check.py --capture-test  # пробует сделать тестовый снимок

Что делает:
    1. Проверяет, какие SDK установлены (pyzed, pyrealsense2, cv2).
    2. Опрашивает каждый адаптер и печатает список физически подключённых камер.
    3. (Опционально) пытается открыть каждую и сделать тестовый RGB-кадр.

Скрипт можно запускать БЕЗ Django (имеет ленивый импорт apps.cameras).
"""
from __future__ import annotations

import argparse
import contextlib
import io
import os
import sys
import traceback
from pathlib import Path

# На Windows форсируем UTF-8 stdout для кириллицы.
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
        sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    except Exception:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")


def setup_django() -> None:
    """Минимальная инициализация Django для импорта adapters/."""
    os.environ.setdefault(
        "DJANGO_SETTINGS_MODULE",
        os.environ.get("DJANGO_SETTINGS_MODULE", "config.settings.dev"),
    )
    # Гарантируем, что корень проекта в PYTHONPATH.
    root = Path(__file__).resolve().parent.parent
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import django

    django.setup()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1] if __doc__ else "Camera diag")
    parser.add_argument("--kind", help="Проверить только адаптер с этим kind.")
    parser.add_argument("--include-mock", type=int, default=1, help="Включать ли mock-устройство в discovery.")
    parser.add_argument("--capture-test", action="store_true",
                        help="Сделать тестовый RGB-кадр с каждой камеры.")
    parser.add_argument("--json", action="store_true",
                        help="Вывод в JSON (для интеграции с UI).")
    args = parser.parse_args()

    try:
        setup_django()
    except Exception as exc:
        print(f"[camera_check][warn] Django setup failed: {exc}; продолжаю без него.")

    from apps.cameras.adapters import (
        DISCOVERY_ADAPTERS,
        list_all_devices,
    )

    report: dict = {"sdks": {}, "devices": [], "captures": []}

    for cls in DISCOVERY_ADAPTERS:
        try:
            available = cls.is_sdk_available()
        except Exception as exc:
            available = False
            report["sdks"][cls.KIND] = {"available": False, "error": str(exc)}
            continue
        info = {"available": bool(available), "class": cls.__name__}
        report["sdks"][cls.KIND] = info

    devices = list_all_devices(include_mock=bool(args.include_mock))
    report["devices"] = devices

    if args.kind:
        devices = [d for d in devices if d.get("kind") == args.kind]

    if args.capture_test:
        from apps.cameras.adapters import CameraManager

        mgr = CameraManager.instance()
        for dev in devices:
            kind = dev["kind"]
            serial = dev.get("serial", "")
            if not dev.get("sdk_available"):
                report["captures"].append({"kind": kind, "serial": serial, "status": "sdk-not-available"})
                continue
            try:
                with mgr.acquire(kind, serial) as adapter:
                    frame = adapter.capture_rgb()
                shape = frame.rgb.shape if frame.has_rgb() else None
                report["captures"].append({
                    "kind": kind,
                    "serial": serial,
                    "status": "ok",
                    "rgb_shape": list(shape) if shape else None,
                    "is_mock": frame.is_mock,
                    "timestamp": frame.timestamp,
                })
            except Exception as exc:
                report["captures"].append({
                    "kind": kind,
                    "serial": serial,
                    "status": "failed",
                    "error": str(exc),
                    "trace": traceback.format_exc(limit=3),
                })
            finally:
                with contextlib.suppress(Exception):
                    mgr.close(kind, serial)
    if args.json:
        import json

        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    # human-readable
    print("\n=== SDK status ===")
    for k, info in report["sdks"].items():
        flag = "OK" if info.get("available") else "MISSING"
        print(f"  [{flag:<7}] {k:<25} {info.get('class', '')}")
        if "error" in info:
            print(f"            error: {info['error']}")

    print("\n=== Discovered devices ===")
    if not report["devices"]:
        print("  (нет устройств — попробуйте --include-mock 1)")
    for dev in report["devices"]:
        sdk_flag = "✓" if dev.get("sdk_available") else "✗"
        print(f"  {sdk_flag} {dev['kind']:<20} serial={dev.get('serial', ''):<20} "
              f"model={dev.get('model_name', '')[:40]:<40} "
              f"rgb={dev.get('supports_rgb')} depth={dev.get('supports_depth')} pc={dev.get('supports_point_cloud')}")
        if dev.get("error"):
            print(f"      error: {dev['error']}")

    if args.capture_test:
        print("\n=== Capture test ===")
        for cap in report["captures"]:
            status = cap.get("status", "?")
            marker = "✓" if status == "ok" else "✗"
            print(f"  {marker} {cap['kind']:<20} serial={cap.get('serial', ''):<20} "
                  f"status={status} shape={cap.get('rgb_shape')}")
            if cap.get("error"):
                print(f"      error: {cap['error'][:120]}")

    failed = any(c.get("status") not in {"ok", "sdk-not-available"} for c in report["captures"])
    return 1 if (args.capture_test and failed) else 0


if __name__ == "__main__":
    sys.exit(main())
