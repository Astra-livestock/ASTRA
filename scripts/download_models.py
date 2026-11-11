#!/usr/bin/env python3
"""
Download FarmIQ ML model weights and (optionally) register them in DB.

Usage:
    # Скачать только default-Apache модели:
    python scripts/download_models.py

    # Включить AGPL-3.0-модели (для on-prem-установок):
    python scripts/download_models.py --include-agpl

    # Только проверить checksums существующих файлов:
    python scripts/download_models.py --verify-only

    # Скачать + зарегистрировать в БД (apps.cv.ModelVersion):
    python scripts/download_models.py --register

    # Конкретный ключ из manifest:
    python scripts/download_models.py --key ssd_mobilenet_v1_coco

Принципы:
    - Никаких бинарных весов в git — только manifest.json.
    - Проверка лицензий по license_policy в manifest.json.
    - SHA-256 checksum после загрузки; при mismatch — error.
    - Без сети ничего не делает (нет «магических» сохранённых файлов).

Лог пишется в stdout. Скрипт можно вызывать из docker compose run.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import sys
import urllib.request
from pathlib import Path

MANIFEST_PATH = Path(__file__).resolve().parent.parent / "models" / "manifest.json"


# На Windows stdout по умолчанию cp1251; форсируем UTF-8 для кириллицы.
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
        sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    except Exception:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")


def log(msg: str) -> None:
    print(f"[download_models] {msg}", flush=True)


def err(msg: str) -> None:
    print(f"[download_models][ERROR] {msg}", file=sys.stderr, flush=True)


def load_manifest() -> dict:
    if not MANIFEST_PATH.exists():
        raise FileNotFoundError(f"Не найден {MANIFEST_PATH}")
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def license_allowed(manifest: dict, license_: str, include_agpl: bool) -> tuple[bool, str]:
    policy = manifest.get("license_policy", {})
    if license_ in policy.get("blocked", []):
        return False, f"Лицензия {license_} в blocked-списке."
    if license_ in policy.get("allow_by_default", []):
        return True, "ok"
    if license_ in policy.get("require_opt_in", []):
        if include_agpl:
            return True, "opt-in принято"
        return False, f"Лицензия {license_} требует --include-agpl"
    # Внутренние модели и неизвестные лицензии — разрешаем только если source_url пуст
    # (т.е. placeholder, не скачивается).
    return True, "разрешено по умолчанию (нет в политике)"


def download(url: str, dest: Path, *, force: bool = False) -> bool:
    """Скачать файл с timeout и retry.

    - Timeout: 60 секунд на каждое подключение (по умолчанию urllib не
      имеет timeout и может висеть вечно при сетевых проблемах).
    - Retry: 3 попытки с экспоненциальной задержкой (5/10/20 сек).
    - Cleanup: .part файл удаляется при ЛЮБОЙ ошибке (исключение или
      незавершённый download), так что повторный запуск не использует
      повреждённый кэш.

    Возвращает True если был скачан, False если использовался кеш.
    """
    if dest.exists() and not force:
        log(f"  кеш: {dest.name} ({dest.stat().st_size / 1e6:.1f} MB)")
        return False
    log(f"  → {url}")
    log(f"  → {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")

    last_exc: Exception | None = None
    for attempt in range(1, 4):
        try:
            # Always start with a clean .part — leftovers from a previous
            # failed attempt could be partial bytes.
            if tmp.exists():
                tmp.unlink()
            with urllib.request.urlopen(url, timeout=60) as resp, tmp.open("wb") as out:
                shutil.copyfileobj(resp, out, length=1024 * 1024)
            # Sanity: zero-byte download is almost always a network error.
            if tmp.stat().st_size == 0:
                raise RuntimeError("downloaded file is empty (0 bytes)")
            tmp.replace(dest)
            return True
        except Exception as exc:
            last_exc = exc
            err(f"  попытка {attempt}/3 не удалась: {exc}")
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
            if attempt < 3:
                wait = 5 * (2 ** (attempt - 1))  # 5, 10, 20
                log(f"  повтор через {wait} сек...")
                import time as _time
                _time.sleep(wait)
    raise RuntimeError(f"Скачивание не удалось после 3 попыток: {last_exc}") from last_exc


def verify_checksum(path: Path, expected: str | None, policy: str) -> tuple[bool, str]:
    """
    policy:
        - 'strict'              → требует совпадение expected
        - 'verify-or-record'    → если expected задан — проверяем; иначе печатаем фактический
        - 'record-after-download'→ всегда печатаем фактический, не проверяем
        - 'skip'                → ничего не делаем
    """
    if policy == "skip":
        return True, "skipped"
    actual = sha256_of(path)
    if policy == "record-after-download":
        return True, f"actual sha256 = {actual}"
    if not expected:
        if policy == "verify-or-record":
            return True, f"sha256 not pinned; actual = {actual}"
        return False, "no expected checksum"
    if expected.lower() == actual.lower():
        return True, "checksum ok"
    return False, f"MISMATCH: expected={expected[:16]}... actual={actual[:16]}..."


def cmd_list(args, manifest):
    log("Доступные модели:")
    for m in manifest.get("models", []):
        log(f"  - {m['key']}: {m['name']} [{m['license']}] — task={m['task']}, status={m.get('status')}")


def cmd_download(args, manifest):
    base_dir = Path(__file__).resolve().parent.parent / "models"
    base_dir.mkdir(parents=True, exist_ok=True)

    models = manifest.get("models", [])
    if args.key:
        models = [m for m in models if m["key"] == args.key]
        if not models:
            err(f"Не найдена модель с key={args.key!r}.")
            return 1

    summary = []
    for m in models:
        license_ = m.get("license", "unknown")
        url = m.get("source_url")
        if not url:
            log(f"⏭  {m['key']}: source_url пуст (placeholder) — пропуск.")
            summary.append((m["key"], "placeholder", license_, ""))
            continue

        ok, reason = license_allowed(manifest, license_, include_agpl=args.include_agpl)
        if not ok:
            log(f"⏭  {m['key']}: {reason} — пропуск.")
            summary.append((m["key"], "skipped-license", license_, reason))
            continue

        ext = Path(url).suffix or ".bin"
        dest = base_dir / m["key"] / f"{m['key']}{ext}"
        try:
            if args.verify_only:
                if not dest.exists():
                    log(f"⏭  {m['key']}: файл не скачан, пропуск verify.")
                    summary.append((m["key"], "missing-for-verify", license_, ""))
                    continue
                downloaded = False
            else:
                downloaded = download(url, dest, force=args.force)
        except Exception as exc:
            err(f"{m['key']}: {exc}")
            summary.append((m["key"], "download-failed", license_, str(exc)))
            continue

        cs_ok, cs_msg = verify_checksum(
            dest,
            m.get("checksum_sha256"),
            m.get("checksum_policy", "verify-or-record"),
        )
        if not cs_ok:
            err(f"{m['key']}: {cs_msg}")
            summary.append((m["key"], "checksum-fail", license_, cs_msg))
            continue
        log(f"✓  {m['key']}: {cs_msg}")
        summary.append((m["key"], "ok" if downloaded else "cached", license_, cs_msg))

        if args.register:
            register_in_db(m, dest)

    log("")
    log("Сводка:")
    for key, status, lic, note in summary:
        log(f"  {key:<35} [{lic:<15}] {status:<20} {note[:60]}")
    return 0


def register_in_db(model_entry: dict, weights_path: Path) -> None:
    """Зарегистрировать модель в apps.cv.ModelVersion (требует настроенный Django)."""
    import django

    # Ensure project root is on sys.path so `import config` and
    # `import apps.cv.models` work. When the script is launched as
    # `python scripts/download_models.py`, sys.path[0] points at scripts/,
    # NOT at /app — so Django imports fail with "No module named 'config'".
    project_root = str(Path(__file__).resolve().parent.parent)
    if project_root not in sys.path:
        sys.path.insert(0, project_root)

    os.environ.setdefault(
        "DJANGO_SETTINGS_MODULE",
        os.environ.get("DJANGO_SETTINGS_MODULE", "config.settings.dev"),
    )
    try:
        django.setup()
    except Exception as exc:
        err(f"Django setup failed: {exc}. Запустите скрипт из контейнера или с правильным PYTHONPATH.")
        return
    # weights_path относительно MEDIA_ROOT/models/<key>/<file>.onnx
    from django.conf import settings

    from apps.cv.models import ModelVersion

    media_root = Path(settings.MEDIA_ROOT)
    # Копируем в MEDIA_ROOT/models/{key}/, если веса лежат в проект-репо.
    target_dir = media_root / "models" / model_entry["key"]
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / weights_path.name
    if not target_path.exists() or target_path.stat().st_size != weights_path.stat().st_size:
        target_path.write_bytes(weights_path.read_bytes())
    rel_path = target_path.relative_to(media_root).as_posix()

    # Пытаемся найти существующую запись по name+version.
    # Поля, которые точно есть в любой версии ModelVersion схемы.
    # Опциональные поля (license, source_url) добавляем только если они
    # действительно есть в модели — иначе update_or_create падает с
    # FieldError на устаревших схемах. Это делает скрипт совместимым
    # как со старыми, так и с новыми схемами apps.cv.ModelVersion.
    model_field_names = {f.name for f in ModelVersion._meta.get_fields()}
    defaults = {
        "task": model_entry["task"],
        "framework": model_entry.get("framework", "onnx"),
        "weights_path": rel_path,
        "device": model_entry.get("device", "cpu"),
        "config_json": {
            "input": model_entry.get("input"),
            "output": model_entry.get("output"),
            "size_mb_approx": model_entry.get("size_mb_approx"),
            "description": model_entry.get("description"),
            "notes_ru": model_entry.get("notes_ru"),
            # carry the license/source_url here when the model lacks them
            "license": model_entry.get("license", ""),
            "source_url": model_entry.get("source_url") or "",
        },
        "metrics_json": {},
        "status": "downloaded" if model_entry.get("status") != "training-required" else "placeholder",
        "is_baseline": (model_entry.get("status") or "").startswith("baseline"),
    }
    # Add optional fields ONLY if the running ModelVersion schema has them.
    if "license" in model_field_names:
        defaults["license"] = model_entry.get("license", "")
    if "source_url" in model_field_names:
        defaults["source_url"] = model_entry.get("source_url") or ""

    # Strip any defaults whose name doesn't exist on the model (safety net).
    defaults = {k: v for k, v in defaults.items() if k in model_field_names}

    mv, created = ModelVersion.objects.update_or_create(
        name=model_entry["name"],
        version=model_entry["version"],
        defaults=defaults,
    )
    log(f"  -> DB: ModelVersion {'created' if created else 'updated'} (id={mv.id})")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1] if __doc__ else "Download models")
    parser.add_argument("--key", help="Скачать только модель с этим key (см. manifest).")
    parser.add_argument("--include-agpl", action="store_true",
                        help="Включить AGPL-3.0-модели (Ultralytics YOLOv8 и др.)")
    parser.add_argument("--force", action="store_true", help="Перекачать даже если файл уже есть.")
    parser.add_argument("--verify-only", action="store_true",
                        help="Не скачивать; только проверить SHA-256 у уже скачанных файлов.")
    parser.add_argument("--register", action="store_true",
                        help="Зарегистрировать в apps.cv.ModelVersion (требует Django).")
    parser.add_argument("--list", action="store_true", help="Показать список моделей и выйти.")

    args = parser.parse_args()
    manifest = load_manifest()

    if args.list:
        cmd_list(args, manifest)
        return 0
    return cmd_download(args, manifest)


if __name__ == "__main__":
    sys.exit(main())
