"""Диагностика железа/окружения CV Laboratory из CLI.

Печатает тот же snapshot, что и дашборд (`apps.cv_lab.services.system_info`), но для
ТОГО окружения, где запущена команда:

  * на физическом хосте  → реальные CPU/RAM/GPU хоста;
  * внутри контейнера     → ресурсы контейнера (на Windows — виртуальной машины WSL2).

Примеры:
  python manage.py cv_hardware_report             # читаемая таблица
  python manage.py cv_hardware_report --json      # машинный JSON (для healthcheck/мониторинга)

ВАЖНО: чтобы увидеть железо физического ПК, запускайте команду на ХОСТЕ (не через
`docker compose run`/`docker exec`). Если хостовый venv был перенесён со старого ПК и
сломан, пересоберите его или поставьте зависимости в свежий Python.
"""
from __future__ import annotations

import json

from django.core.management.base import BaseCommand

from apps.cv_lab.services.system_info import get_system_snapshot


class Command(BaseCommand):
    help = "Показать снимок окружения/CPU/GPU/библиотек (railway-команда для хоста и контейнера)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--json",
            action="store_true",
            dest="as_json",
            help="Вывести snapshot как JSON (для мониторинга/healthcheck).",
        )

    def handle(self, *args, **options):
        snap = get_system_snapshot()

        if options.get("as_json"):
            self.stdout.write(json.dumps(snap, ensure_ascii=False, indent=2, default=str))
            return

        env = snap.get("environment", {}) or {}
        cpu = snap.get("cpu", {}) or {}
        gpu = snap.get("gpu", {}) or {}
        torch = snap.get("torch", {}) or {}
        onnx = snap.get("onnxruntime", {}) or {}

        w = self.stdout.write
        w(self.style.MIGRATE_HEADING("=== CV Laboratory — диагностика окружения ==="))
        w(f"Собрано (collected_at): {snap.get('collected_at')}  | source: {snap.get('source')}")

        w(self.style.MIGRATE_HEADING("\n[Окружение]"))
        w(f"  OS:            {env.get('os')} {env.get('os_release') or ''}".rstrip())
        w(f"  Архитектура:   {env.get('architecture')}")
        w(f"  Python:        {env.get('python_implementation')} {env.get('python_version')}")
        in_container = env.get("in_container")
        w(f"  В контейнере:  {'ДА' if in_container else 'нет'}"
          + (f"  (маркеры: {', '.join(env.get('container_indicators') or [])})" if in_container else ""))
        if env.get("is_wsl"):
            w("  WSL2:          обнаружено")
        if env.get("note"):
            w(self.style.WARNING(f"  ! {env['note']}"))

        w(self.style.MIGRATE_HEADING("\n[CPU / RAM]"))
        w(f"  CPU ядер (логич./физич.): {cpu.get('cpu_count_logical')} / {cpu.get('cpu_count_physical')}")
        w(f"  CPU загрузка:  {cpu.get('cpu_percent')} %")
        w(f"  RAM:           {cpu.get('ram_used_mb')} / {cpu.get('ram_total_mb')} MB ({cpu.get('ram_percent')} %)")

        w(self.style.MIGRATE_HEADING("\n[GPU]"))
        if gpu.get("available"):
            for d in gpu.get("devices", []):
                w(f"  #{d.get('index')} {d.get('name')} — "
                  f"{d.get('memory_used_mb')}/{d.get('memory_total_mb')} MB, "
                  f"util {d.get('utilization_pct')} %, t {d.get('temperature_c')}°C")
        else:
            w(self.style.WARNING(f"  Недоступен [{gpu.get('status')}]: {gpu.get('reason')}"))
            if gpu.get("note"):
                w(f"  {gpu['note']}")

        w(self.style.MIGRATE_HEADING("\n[ML/CV]"))
        if torch.get("installed"):
            w(f"  PyTorch:       {torch.get('version')} (сборка: {torch.get('build')}, "
              f"CUDA-сборка: {torch.get('cuda_build') or '—'}, "
              f"CUDA доступна: {'да' if torch.get('cuda_available') else 'нет'}, "
              f"устройство: {torch.get('device_recommended')})")
            if torch.get("note"):
                w(self.style.WARNING(f"  ! {torch['note']}"))
        else:
            w("  PyTorch:       не установлен")
        if onnx.get("installed"):
            w(f"  ONNX Runtime:  {onnx.get('version')} | providers: {', '.join(onnx.get('providers', []))}")
        else:
            w("  ONNX Runtime:  не установлен")

        libs = snap.get("libraries", {}) or {}
        installed = {k: v for k, v in libs.items() if v}
        w(f"  Библиотеки:    {', '.join(f'{k}={v}' for k, v in installed.items()) or '—'}")
