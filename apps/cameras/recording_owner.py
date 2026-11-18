"""
Владелец живой записи (T-23, F-019 аудита).

Поток записи (GenericRecordingWorker) живёт в памяти процесса, который принял
команду start. В gunicorn несколько процессов, и команда stop может попасть в
другой процесс: у него нет потока записи. Поэтому:

* при старте запись помечается владельцем — ``<хост>:<pid>`` процесса;
* владелец держит в Redis отметку «жив» (TTL 30 с) и раз в секунду в фоновом
  потоке обрабатывает свои записи: выполняет запрошенную остановку и
  завершает записи, остановившиеся по лимиту времени или кадров;
* stop/cancel в чужом процессе не трогают поток: они ставят флаг в БД и ждут,
  пока владелец завершит запись;
* если владельца нет (процесс перезапущен), запись получает объяснимый
  итоговый статус по сохранённым файлам — при stop и периодической задачей
  apps.cameras.tasks.reconcile_recordings.

Live recording ownership: commands reach the process that owns the recording
thread through a DB flag; recordings of a dead owner get an explained status.
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import time

from django.conf import settings
from django.core.cache import cache
from django.db import close_old_connections

logger = logging.getLogger(__name__)

OWNER_KEY = "cameras:recording-owner:{}"
OWNER_TTL = 30
TICK_SEC = 1.0

_watcher: threading.Thread | None = None
_watcher_lock = threading.Lock()


def owner_id() -> str:
    """Идентификатор текущего процесса (pid меняется после fork воркера gunicorn)."""
    return f"{socket.gethostname()}:{os.getpid()}"


def mark_alive(owner: str | None = None) -> None:
    cache.set(OWNER_KEY.format(owner or owner_id()), 1, OWNER_TTL)


def is_alive(owner: str) -> bool:
    return bool(cache.get(OWNER_KEY.format(owner)))


def _loop() -> None:  # pragma: no cover - фоновый поток; один шаг проверяется через process_owner_commands
    from .recording_services import process_owner_commands

    while True:
        try:
            close_old_connections()
            mark_alive()
            process_owner_commands()
        except Exception:
            logger.exception("recording owner watcher failed")
        time.sleep(TICK_SEC)


def ensure_watcher() -> None:
    """Запустить фоновый поток владельца в этом процессе (один на процесс)."""
    global _watcher
    mark_alive()
    if not getattr(settings, "RECORDING_OWNER_WATCHER", True):
        return
    with _watcher_lock:
        if _watcher is None or not _watcher.is_alive():
            _watcher = threading.Thread(target=_loop, name="recording-owner", daemon=True)
            _watcher.start()
