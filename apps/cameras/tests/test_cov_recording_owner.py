"""Владелец живой записи (T-23, F-019 аудита).

Процессы A и B моделируются разными owner_id: поток записи есть только у A.
Остановка из B передаётся A через БД; если A нет, запись получает
объяснимый итог по сохранённым файлам.
"""
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core.cache import cache

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cameras import recording_owner, storage, tasks
from apps.cameras import recording_services as rs
from apps.cameras.adapters import CameraError
from apps.cameras.models import RecordingSession
from apps.cameras.tests.factories import CameraDeviceFactory

pytestmark = pytest.mark.django_db
MANAGER = SimpleNamespace(get_lock=lambda kind, serial: threading.Lock())
S = RecordingSession.Status


class Adapter:
    """Адаптер процесса-владельца: держит «поток» записи в памяти."""

    def __init__(self):
        self.active = set()

    def start_recording(self, fps, params):
        self.active.add(params["recording_id"])
        return {"recording_id": params["recording_id"]}

    def stop_recording(self, worker_id):
        if worker_id not in self.active:
            raise CameraError("not in this process")
        self.active.discard(worker_id)
        return {"status": "completed", "frames_count": 7}

    def list_active_recordings(self):
        return list(self.active)


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    cache.clear()


@pytest.fixture
def env():
    tenant = TenantFactory()
    return SimpleNamespace(tenant=tenant, user=UserFactory(tenant=tenant, role="admin"),
                           camera=CameraDeviceFactory(tenant=tenant), adapter=Adapter())


def as_process(name):
    return mock.patch.object(recording_owner, "owner_id", return_value=f"host:{name}")


def start_as_a(env):
    with as_process("A"), mock.patch.object(rs, "get_adapter_for", return_value=env.adapter):
        return rs.start_recording_session(tenant=env.tenant, camera=env.camera, operator=env.user, manager=MANAGER)


def owner_step(env):
    with as_process("A"), mock.patch.object(rs, "get_adapter_for", return_value=env.adapter):
        return rs.process_owner_commands(manager=MANAGER)


def test_stop_from_other_process_is_done_by_owner(env):
    rec = start_as_a(env)
    assert rec.metadata_json["owner"] == "host:A" and recording_owner.is_alive("host:A")
    with as_process("B"):
        rec = rs.stop_recording_session(RecordingSession.objects.get(pk=rec.pk))
    assert rec.status == S.STOPPING and rec.metadata_json["stop_requested"]
    assert owner_step(env) == 1
    rec.refresh_from_db()
    assert rec.status == S.COMPLETED and rec.frames_count == 7  # не FAILED из чужого процесса
    with as_process("B"):  # повтор stop безвреден
        assert rs.stop_recording_session(rec).status == S.COMPLETED
    assert owner_step(env) == 0


def test_cancel_from_other_process(env):
    rec = start_as_a(env)
    with as_process("B"):
        rs.cancel_recording_session(rec)
    owner_step(env)
    rec.refresh_from_db()
    assert rec.status == S.CANCELLED


def test_stop_in_owner_process_and_repeat(env):
    rec = start_as_a(env)
    with as_process("A"), mock.patch.object(rs, "get_adapter_for", return_value=env.adapter):
        assert rs.stop_recording_session(rec, manager=MANAGER).status == S.COMPLETED
        stale = RecordingSession.objects.get(pk=rec.pk)
        stale.status = S.RUNNING  # устаревшая копия из другого потока
        assert rs.stop_recording_session(stale, manager=MANAGER).status == S.COMPLETED


def test_remote_stop_waits_for_owner(env, settings):
    settings.RECORDING_STOP_WAIT_SEC = 5
    rec = start_as_a(env)
    with as_process("B"), mock.patch.object(rs.time, "sleep", side_effect=lambda _: owner_step(env)):
        rec = rs.stop_recording_session(rec)
    assert rec.status == S.COMPLETED


def test_remote_stop_of_already_finished_recording(env):
    rec = start_as_a(env)
    RecordingSession.objects.filter(pk=rec.pk).update(status=S.COMPLETED)
    with as_process("B"):
        assert rs._request_remote_stop(rec, cancel=False).status == S.COMPLETED


def test_owner_finalizes_recording_stopped_by_limit(env):
    rec = start_as_a(env)
    env.adapter.active.clear()  # поток остановился сам по лимиту кадров
    env.adapter.stop_recording = lambda wid: {"status": "completed", "frames_count": 100}
    owner_step(env)
    rec.refresh_from_db()
    assert rec.status == S.COMPLETED and rec.frames_count == 100


def test_owner_step_survives_adapter_error(env):
    rec = start_as_a(env)
    with as_process("A"), mock.patch.object(rs, "get_adapter_for", side_effect=CameraError("usb")):
        rs.process_owner_commands(manager=MANAGER)
    rec.refresh_from_db()
    assert rec.status == S.FAILED and rec.error_message == "usb"


def _write_manifest(rec, frames):
    root = Path(storage.absolute_path_for_recorder(rec.storage_prefix))
    (root / "rgb.mp4").write_bytes(b"x" * 10)
    (root / "manifest.json").write_text(json.dumps({
        "frames_count": frames, "rgb_frames_count": frames, "files": {"rgb": str(root / "rgb.mp4"), "depth_dir": None},
    }), encoding="utf-8")


def test_dead_owner_gives_explained_status(env):
    rec = start_as_a(env)
    _write_manifest(rec, 42)
    cache.clear()  # процесс A перезапущен: отметки «жив» нет
    with as_process("B"):
        rec = rs.stop_recording_session(rec)
    assert rec.status == S.PARTIAL and rec.frames_count == 42
    assert "перезапуск сервера" in rec.error_message and rec.rgb_file_path.endswith("rgb.mp4")
    with as_process("B"):
        assert rs.finalize_orphan_recording(rec).status == S.PARTIAL  # повтор ничего не меняет


def test_dead_owner_without_files_failed(env):
    rec = start_as_a(env)
    cache.clear()
    with as_process("B"):
        rec = rs.stop_recording_session(rec)
    assert rec.status == S.FAILED and "Сохранено кадров: 0" in rec.error_message


def test_reconcile_orphans(env):
    alive = start_as_a(env)
    mine = start_as_a(env)
    RecordingSession.objects.filter(pk=mine.pk).update(metadata_json={"owner": "host:B"})
    dead = start_as_a(env)
    RecordingSession.objects.filter(pk=dead.pk).update(metadata_json={"owner": "host:C"})
    legacy = start_as_a(env)
    RecordingSession.objects.filter(pk=legacy.pk).update(metadata_json={})
    starting = start_as_a(env)
    RecordingSession.objects.filter(pk=starting.pk).update(metadata_json={}, status=S.PENDING)
    with as_process("B"):
        assert tasks.reconcile_recordings() == 2
    statuses = {r.pk: r.status for r in RecordingSession.objects.all()}
    assert statuses[dead.pk] == S.FAILED and statuses[legacy.pk] == S.FAILED
    assert statuses[alive.pk] == S.RUNNING and statuses[mine.pk] == S.RUNNING and statuses[starting.pk] == S.PENDING


def test_ensure_watcher_starts_one_thread(settings):
    settings.RECORDING_OWNER_WATCHER = True
    thread = mock.Mock()
    thread.is_alive.return_value = True
    with mock.patch.object(recording_owner, "_watcher", None), \
            mock.patch.object(recording_owner.threading, "Thread", return_value=thread) as make:
        recording_owner.ensure_watcher()
        recording_owner.ensure_watcher()
    assert make.call_count == 1 and thread.start.call_count == 1


def test_owner_id_is_host_and_pid():
    import os

    assert recording_owner.owner_id().endswith(f":{os.getpid()}")


def test_dead_owner_with_broken_manifest(env):
    rec = start_as_a(env)
    root = Path(storage.absolute_path_for_recorder(rec.storage_prefix))
    (root / "manifest.json").write_text("{broken", encoding="utf-8")
    cache.clear()
    with as_process("B"):
        rec = rs.stop_recording_session(rec)
    assert rec.status == S.FAILED and "Сохранено кадров: 0" in rec.error_message
