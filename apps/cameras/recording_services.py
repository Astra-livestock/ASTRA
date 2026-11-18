"""
Recording orchestration services.

Что внутри:
    - start_recording_session(camera, kind, fps, params, ...) — стартует запись.
    - stop_recording_session(recording) — корректно останавливает.
    - cancel_recording_session(recording) — принудительная отмена.
    - start_multi_camera_session(tenant, cameras, mode, sync_mode, params, operator)
    - stop_multi_camera_session(multi)
    - _ingest_recording_result(recording, result) — записать итог в БД + storage.

Архитектура:
    1. RecordingSession создаётся в статусе PENDING.
    2. Открываем адаптер через CameraManager (с RLock на эту камеру).
    3. Вычисляем абсолютный путь storage_root через storage.absolute_path_for_recorder.
    4. Вызываем adapter.start_recording(fps, params={..., storage_root, slot_lock}).
    5. Worker крутится в фоновом потоке, status RUNNING.
    6. На stop: adapter.stop_recording(recording_id) → RecordingResult → пишем в БД.

Безопасность tenant:
    - camera/camera_session/multi_session должны принадлежать одному tenant.
    - storage_prefix камера не может изменить (генерируется автоматически).
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable

from django.conf import settings
from django.db import transaction
from django.utils import timezone as dj_tz
from django.utils.translation import gettext

from . import recording_owner, storage
from .adapters import (
    CameraError,
    CameraManager,
)
from .models import (
    CameraDevice,
    CameraSession,
    MultiCameraSession,
    MultiCameraSessionDevice,
    RecordingSession,
)
from .services import get_adapter_for

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Single-camera recording
# ---------------------------------------------------------------------------
@transaction.atomic
def start_recording_session(
    *,
    tenant,
    camera: CameraDevice,
    operator,
    kind: str = "rgb_video",
    fps: int = 15,
    camera_session: CameraSession | None = None,
    multi_session: MultiCameraSession | None = None,
    duration_max_sec: int | None = None,
    frames_max: int | None = None,
    params: dict | None = None,
    manager: CameraManager | None = None,
) -> RecordingSession:
    """
    Создать RecordingSession и запустить фоновый recording worker.

    Возвращает RecordingSession в статусе RUNNING. Worker'у даётся
    storage_root (абсолютный) и slot_lock конкретной камеры, чтобы
    отдельные capture в той же сессии не конкурировали с записью.
    """
    # tenant isolation
    if camera.tenant_id != tenant.id:
        raise ValueError(gettext("Камера принадлежит другому хозяйству."))
    if camera_session is not None and camera_session.tenant_id != tenant.id:
        raise ValueError(gettext("Сессия съёмки принадлежит другому хозяйству."))
    if multi_session is not None and multi_session.tenant_id != tenant.id:
        raise ValueError(gettext("MultiСессия съёмки принадлежит другому хозяйству."))

    if kind not in {c.value for c in RecordingSession.Kind}:
        raise ValueError(f"Unknown recording kind: {kind!r}")

    # Создаём запись в БД.
    rec = RecordingSession.objects.create(
        tenant=tenant,
        camera=camera,
        camera_session=camera_session,
        multi_session=multi_session,
        kind=kind,
        status=RecordingSession.Status.PENDING,
        fps_target=int(fps),
        duration_max_sec=duration_max_sec,
        frames_max=frames_max,
        metadata_json={
            "operator_id": str(operator.id) if operator and getattr(operator, "id", None) else None,
            "params_input": params or {},
        },
    )

    # Абсолютный путь — где worker будет писать файлы.
    storage_root_abs = storage.absolute_path_for_recorder(rec.storage_prefix)

    # Открываем адаптер и берём lock.
    manager = manager or CameraManager.instance()
    # Ошибки SDK и адаптера (SdkUnavailableError, NotSupportedError) пробрасываются
    # наверх: функция атомарна, поэтому запись RecordingSession откатывается вместе
    # с ними — незапущенных «висящих» записей не остаётся.
    adapter = get_adapter_for(camera, manager=manager)

    slot_lock = manager.get_lock(camera.kind, camera.serial_number)

    info = adapter.start_recording(
        fps=int(fps),
        params={
            "storage_root": storage_root_abs,
            "kind": kind,
            "duration_max_sec": duration_max_sec,
            "frames_max": frames_max,
            "recording_id": str(rec.id),
            "slot_lock": slot_lock,
        },
    )

    rec.status = RecordingSession.Status.RUNNING
    rec.started_at = dj_tz.now()
    rec.worker_id = info["recording_id"]
    # Поток записи живёт в этом процессе: команды stop/cancel из других
    # процессов передаются ему через БД (recording_owner).
    rec.metadata_json = {**(rec.metadata_json or {}), "owner": recording_owner.owner_id()}
    rec.save(update_fields=["status", "started_at", "worker_id", "metadata_json"])
    recording_owner.ensure_watcher()

    # Манифест для recovery (на случай падения процесса).
    try:
        storage.write_recording_manifest(
            rec.storage_prefix,
            {
                "recording_id": str(rec.id),
                "camera_id": str(camera.id),
                "camera_kind": camera.kind,
                "kind": kind,
                "fps_target": int(fps),
                "status": "running",
                "started_at": rec.started_at.isoformat() if rec.started_at else None,
                "tenant_id": str(tenant.id),
                "camera_session_id": str(camera_session.id) if camera_session else None,
                "multi_session_id": str(multi_session.id) if multi_session else None,
            },
        )
        rec.manifest_path = storage.safe_join(rec.storage_prefix, "manifest.json")
        rec.save(update_fields=["manifest_path"])
    except Exception as exc:
        logger.warning("write_recording_manifest failed: %s", exc)
    return rec


ACTIVE_STATUSES = {
    RecordingSession.Status.RUNNING,
    RecordingSession.Status.STOPPING,
    RecordingSession.Status.PENDING,
}
_stop_locks: dict[str, threading.Lock] = {}
_stop_locks_guard = threading.Lock()


def _stop_lock(recording_id) -> threading.Lock:
    with _stop_locks_guard:
        return _stop_locks.setdefault(str(recording_id), threading.Lock())


def stop_recording_session(
    recording: RecordingSession,
    *,
    manager: CameraManager | None = None,
    cancel: bool = False,
) -> RecordingSession:
    """Корректно остановить запись и записать итог в БД.

    Запись останавливает процесс-владелец потока записи. Команда из другого
    процесса ставит флаг и ждёт итог (RECORDING_STOP_WAIT_SEC); если владельца
    нет, запись завершается по сохранённым файлам. Повторный вызов безопасен.
    """
    if recording.status not in ACTIVE_STATUSES:
        return recording  # уже не идёт
    owner = (recording.metadata_json or {}).get("owner")
    if owner and owner != recording_owner.owner_id():
        if recording_owner.is_alive(owner):
            return _request_remote_stop(recording, cancel=cancel)
        return finalize_orphan_recording(recording)
    return _stop_locally(recording, manager=manager, cancel=cancel)


def _stop_locally(recording: RecordingSession, *, manager: CameraManager | None, cancel: bool) -> RecordingSession:
    with _stop_lock(recording.id):
        # другой поток этого процесса мог уже завершить запись
        recording.refresh_from_db()
        if recording.status not in ACTIVE_STATUSES:
            return recording
        recording.status = RecordingSession.Status.STOPPING
        recording.save(update_fields=["status"])

        manager = manager or CameraManager.instance()
        try:
            adapter = get_adapter_for(recording.camera, manager=manager)
            result = adapter.stop_recording(recording.worker_id)
        except CameraError as exc:
            recording.status = RecordingSession.Status.FAILED
            recording.error_message = str(exc)
            recording.finished_at = dj_tz.now()
            recording.save(update_fields=["status", "error_message", "finished_at"])
            return recording

        rec = _ingest_recording_result(recording, result)
        if cancel and rec.status in {RecordingSession.Status.COMPLETED, RecordingSession.Status.PARTIAL}:
            rec.status = RecordingSession.Status.CANCELLED
            rec.save(update_fields=["status"])
        return rec


def _request_remote_stop(recording: RecordingSession, *, cancel: bool) -> RecordingSession:
    """Передать остановку владельцу через БД и дождаться итога."""
    with transaction.atomic():
        rec = RecordingSession.objects.select_for_update().get(pk=recording.pk)
        if rec.status not in ACTIVE_STATUSES:
            return rec
        md = dict(rec.metadata_json or {})
        md["stop_requested"] = True
        if cancel:
            md["stop_mode"] = "cancel"
        rec.metadata_json = md
        rec.status = RecordingSession.Status.STOPPING
        rec.save(update_fields=["metadata_json", "status"])
    deadline = time.monotonic() + float(getattr(settings, "RECORDING_STOP_WAIT_SEC", 15))
    while time.monotonic() < deadline:
        time.sleep(0.5)
        rec.refresh_from_db()
        if rec.status not in ACTIVE_STATUSES:
            break
    return rec


def process_owner_commands(*, manager: CameraManager | None = None) -> int:
    """Шаг владельца: выполнить запрошенные остановки и завершить записи,
    остановившиеся по лимиту. Возвращает число активных записей процесса."""
    me = recording_owner.owner_id()
    manager = manager or CameraManager.instance()
    active = list(
        RecordingSession.objects.filter(status__in=ACTIVE_STATUSES, metadata_json__owner=me).select_related("camera")
    )
    for rec in active:
        md = rec.metadata_json or {}
        try:
            running = rec.worker_id in get_adapter_for(rec.camera, manager=manager).list_active_recordings()
        except Exception:
            running = False
        if md.get("stop_requested") or not running:
            _stop_locally(rec, manager=manager, cancel=md.get("stop_mode") == "cancel")
    return len(active)


def finalize_orphan_recording(recording: RecordingSession) -> RecordingSession:
    """Запись, чей процесс-владелец остановлен (перезапуск сервера): итог по
    сохранённым файлам — PARTIAL, если кадры есть, иначе FAILED."""
    import json
    from pathlib import Path

    with transaction.atomic():
        rec = RecordingSession.objects.select_for_update().get(pk=recording.pk)
        if rec.status not in ACTIVE_STATUSES:
            return rec
        manifest: dict = {}
        try:
            path = Path(storage.absolute_path_for_recorder(rec.storage_prefix)) / "manifest.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        frames = int(manifest.get("frames_count") or 0)
        files = manifest.get("files") or {}
        result = {
            "status": "partial" if frames else "failed",
            "frames_count": frames,
            "rgb_frames_count": int(manifest.get("rgb_frames_count") or 0),
            "depth_frames_count": int(manifest.get("depth_frames_count") or 0),
            "width": manifest.get("width"),
            "height": manifest.get("height"),
            "rgb_path": Path(files["rgb"]).name if files.get("rgb") else None,
            "depth_dir": Path(files["depth_dir"]).name if files.get("depth_dir") else None,
            "error": gettext(
                "Процесс записи остановлен (перезапуск сервера). Сохранено кадров: {frames}."
            ).format(frames=frames),
        }
        return _ingest_recording_result(rec, result)


def reconcile_orphan_recordings() -> int:
    """Завершить записи, у которых нет живого владельца. Возвращает их число."""
    me = recording_owner.owner_id()
    count = 0
    for rec in RecordingSession.objects.filter(status__in=ACTIVE_STATUSES):
        owner = (rec.metadata_json or {}).get("owner")
        if owner == me or (owner and recording_owner.is_alive(owner)):
            continue
        if rec.status == RecordingSession.Status.PENDING and not owner:
            continue  # ещё запускается в транзакции start_recording_session
        finalize_orphan_recording(rec)
        count += 1
    return count


def cancel_recording_session(
    recording: RecordingSession,
    *,
    manager: CameraManager | None = None,
) -> RecordingSession:
    """Аналогично stop, но статус CANCELLED (даже если кадры частично записаны)."""
    return stop_recording_session(recording, manager=manager, cancel=True)


def retry_recording_upload(recording: RecordingSession) -> RecordingSession:
    """Повторить выгрузку файлов записи, которая завершилась ошибкой выгрузки.

    Повтор безопасен: уже выгруженные файлы с тем же размером пропускаются.
    """
    md = recording.metadata_json or {}
    if not md.get("upload_pending"):
        return recording
    recording.error_message = ""
    return _ingest_recording_result(recording, dict(md.get("worker_result") or {}))


@transaction.atomic
def _ingest_recording_result(
    recording: RecordingSession,
    result: dict,
) -> RecordingSession:
    """Перенести RecordingResult в БД-поля + ingest файлов в storage."""
    storage_root_abs = storage.absolute_path_for_recorder(recording.storage_prefix)
    upload_error = ""
    try:
        ingested = storage.ingest_recording_files_into_storage(
            local_dir=storage_root_abs,
            recording_prefix_path=recording.storage_prefix,
        )
    except Exception as exc:
        logger.warning("ingest_recording_files_into_storage failed: %s", exc)
        ingested = {}
        upload_error = str(exc) or exc.__class__.__name__

    rgb_file = result.get("rgb_path") or result.get("files", {}).get("rgb")
    depth_dir = result.get("depth_dir") or result.get("files", {}).get("depth")

    recording.frames_count = int(result.get("frames_count", 0))
    recording.rgb_frames_count = int(result.get("rgb_frames_count", 0))
    recording.depth_frames_count = int(result.get("depth_frames_count", 0))
    recording.duration_sec = float(result.get("duration_sec", 0.0))
    recording.fps_actual = float(result.get("fps_actual", 0.0))
    recording.width = result.get("width")
    recording.height = result.get("height")
    recording.backend = result.get("backend", "")

    if rgb_file:
        recording.rgb_file_path = storage.safe_join(recording.storage_prefix, rgb_file)
    if depth_dir:
        recording.depth_dir_path = storage.safe_join(recording.storage_prefix, depth_dir)
    recording.manifest_path = storage.safe_join(recording.storage_prefix, "manifest.json")

    # Размер RGB-файла + чексумма (если есть и не sequence).
    try:
        if recording.rgb_file_path:
            data = storage.read_bytes(recording.rgb_file_path)
            recording.size_bytes = len(data)
            import hashlib

            recording.checksum_sha256 = hashlib.sha256(data).hexdigest()
    except Exception as exc:
        logger.info("rgb checksum failed: %s", exc)

    recording.finished_at = dj_tz.now()
    status_value = result.get("status", "completed")
    mapping = {
        "completed": RecordingSession.Status.COMPLETED,
        "partial": RecordingSession.Status.PARTIAL,
        "failed": RecordingSession.Status.FAILED,
        "cancelled": RecordingSession.Status.CANCELLED,
    }
    recording.status = mapping.get(status_value, RecordingSession.Status.COMPLETED)
    if result.get("error"):
        recording.error_message = str(result["error"])[:4000]

    recording.partial_errors = list(result.get("partial_errors", []) or [])
    recording.is_mock = recording.camera.kind == "mock"

    # Запоминаем resulting result для аудита.
    md = dict(recording.metadata_json or {})
    md["worker_result"] = {k: v for k, v in result.items() if k not in {"files"}}
    md["ingested_files_count"] = len(ingested)
    md["upload_pending"] = bool(upload_error)
    recording.metadata_json = md
    if upload_error:
        # Файлы не попали в хранилище: запись не готова, локальные файлы
        # сохранены для повтора (retry_recording_upload).
        recording.status = RecordingSession.Status.FAILED
        recording.error_message = gettext(
            "Файлы записи не выгружены в хранилище: {err}. Локальные файлы сохранены, повторите выгрузку."
        ).format(err=upload_error)[:4000]

    recording.save(update_fields=[
        "frames_count", "rgb_frames_count", "depth_frames_count",
        "duration_sec", "fps_actual", "width", "height",
        "rgb_file_path", "depth_dir_path", "manifest_path",
        "size_bytes", "checksum_sha256",
        "finished_at", "status", "error_message", "partial_errors",
        "is_mock", "metadata_json", "backend",
    ])

    # Если recording был частью multi-camera — обновляем линк.
    if recording.multi_session_id:
        try:
            link = MultiCameraSessionDevice.objects.filter(
                multi_session=recording.multi_session,
                recording=recording,
            ).first()
            if link is not None:
                link.status = {
                    RecordingSession.Status.COMPLETED: MultiCameraSessionDevice.Status.COMPLETED,
                    RecordingSession.Status.PARTIAL: MultiCameraSessionDevice.Status.PARTIAL,
                    RecordingSession.Status.FAILED: MultiCameraSessionDevice.Status.FAILED,
                    RecordingSession.Status.CANCELLED: MultiCameraSessionDevice.Status.CANCELLED,
                }.get(recording.status, MultiCameraSessionDevice.Status.PARTIAL)
                if recording.error_message:
                    link.error_message = recording.error_message
                link.save(update_fields=["status", "error_message"])
        except Exception as exc:
            logger.warning("multi-camera device link update failed: %s", exc)

    return recording


# ---------------------------------------------------------------------------
# Multi-camera recording
# ---------------------------------------------------------------------------
@transaction.atomic
def start_multi_camera_session(
    *,
    tenant,
    cameras: Iterable[CameraDevice],
    operator,
    mode: str = MultiCameraSession.Mode.MANUAL,
    sync_mode: str = MultiCameraSession.SyncMode.SOFTWARE,
    kind: str = "rgb_video",
    fps: int = 15,
    duration_max_sec: int | None = None,
    frames_max: int | None = None,
    species=None,
    location=None,
    name: str = "",
    comment: str = "",
    params: dict | None = None,
    manager: CameraManager | None = None,
) -> MultiCameraSession:
    """
    Создать MultiCameraSession и запустить запись на каждой камере.

    Camera-стороне используется один и тот же kind/fps/duration для простоты.
    Если какая-то камера не открывается — она помечается FAILED, но multi-session
    продолжает работу с остальными.
    """
    cameras = list(cameras)
    if not cameras:
        raise ValueError(gettext("В сессии с нескольких камер нужна хотя бы одна камера."))
    for cam in cameras:
        if cam.tenant_id != tenant.id:
            raise ValueError(gettext('Камера {id} принадлежит другому хозяйству.').format(id=cam.id))
    if species is not None and getattr(species, "tenant_id", None) and species.tenant_id != tenant.id:
        # Species — обычно глобальный справочник, но проверим на всякий случай.
        raise ValueError(gettext("Вид принадлежит другому хозяйству."))
    if location is not None and location.tenant_id != tenant.id:
        raise ValueError(gettext("Локация принадлежит другому хозяйству."))
    if sync_mode not in {c.value for c in MultiCameraSession.SyncMode}:
        sync_mode = MultiCameraSession.SyncMode.SOFTWARE

    # 1) Создаём multi-session.
    multi = MultiCameraSession.objects.create(
        tenant=tenant,
        name=name,
        mode=mode,
        sync_mode=sync_mode,
        species=species,
        location=location,
        operator=operator,
        comment=comment,
        params_json={
            "kind": kind,
            "fps": int(fps),
            "duration_max_sec": duration_max_sec,
            "frames_max": frames_max,
            "input_params": params or {},
        },
        status=MultiCameraSession.Status.PREPARING,
    )

    # 2) Создаём link + recording для каждой камеры.
    started_at = dj_tz.now()
    started_at_monotonic = time.monotonic()
    multi.started_at = started_at
    multi.save(update_fields=["started_at"])

    devices_payload: list[dict] = []
    errors: list[str] = []
    for cam in cameras:
        link = MultiCameraSessionDevice.objects.create(
            tenant=tenant,
            multi_session=multi,
            camera=cam,
            status=MultiCameraSessionDevice.Status.PENDING,
        )
        cam_start_mono = time.monotonic()
        try:
            rec = start_recording_session(
                tenant=tenant,
                camera=cam,
                operator=operator,
                kind=kind,
                fps=fps,
                multi_session=multi,
                duration_max_sec=duration_max_sec,
                frames_max=frames_max,
                params=params,
                manager=manager,
            )
        except Exception as exc:
            link.status = MultiCameraSessionDevice.Status.FAILED
            link.error_message = str(exc)[:2000]
            link.start_offset_ms = (time.monotonic() - started_at_monotonic) * 1000.0
            link.save(update_fields=["status", "error_message", "start_offset_ms"])
            errors.append(f"camera {cam.id}: {exc}")
            devices_payload.append({
                "camera_id": str(cam.id),
                "camera_kind": cam.kind,
                "status": link.status,
                "error": link.error_message,
                "start_offset_ms": link.start_offset_ms,
            })
            continue
        link.recording = rec
        link.status = MultiCameraSessionDevice.Status.RUNNING
        link.start_offset_ms = (time.monotonic() - cam_start_mono) * 1000.0
        link.save(update_fields=["recording", "status", "start_offset_ms"])
        devices_payload.append({
            "camera_id": str(cam.id),
            "camera_kind": cam.kind,
            "recording_id": str(rec.id),
            "kind": rec.kind,
            "status": link.status,
            "start_offset_ms": link.start_offset_ms,
        })

    # 3) Финализируем статус multi-session.
    successes = sum(1 for d in devices_payload if d["status"] == MultiCameraSessionDevice.Status.RUNNING)
    if successes == 0:
        multi.status = MultiCameraSession.Status.FAILED
        multi.error_message = gettext("Ни одна камера не запустилась: ") + " | ".join(errors)
    elif errors:
        multi.status = MultiCameraSession.Status.RUNNING  # Идёт частично.
    else:
        multi.status = MultiCameraSession.Status.RUNNING
    multi.save(update_fields=["status", "error_message"])

    # 4) Manifest.
    try:
        manifest = {
            "multi_session_id": str(multi.id),
            "tenant_id": str(tenant.id),
            "mode": multi.mode,
            "sync_mode": multi.sync_mode,
            "status": multi.status,
            "kind": kind,
            "fps": int(fps),
            "duration_max_sec": duration_max_sec,
            "frames_max": frames_max,
            "started_at": started_at.isoformat(),
            "devices": devices_payload,
            "errors": errors,
        }
        sf = storage.write_multi_camera_manifest(multi.storage_prefix, manifest)
        multi.manifest_path = sf.relative_path
        multi.save(update_fields=["manifest_path"])
    except Exception as exc:
        logger.warning("multi-camera manifest write failed: %s", exc)
    return multi


def stop_multi_camera_session(
    multi: MultiCameraSession,
    *,
    manager: CameraManager | None = None,
) -> MultiCameraSession:
    """
    Остановить запись на всех камерах multi-session. Возвращает обновлённый объект.
    """
    if multi.status in {
        MultiCameraSession.Status.COMPLETED,
        MultiCameraSession.Status.PARTIAL,
        MultiCameraSession.Status.CANCELLED,
        MultiCameraSession.Status.FAILED,
    }:
        return multi

    multi.status = MultiCameraSession.Status.RUNNING  # пока не завершили — статус хранится в running
    multi.save(update_fields=["status"])

    manager = manager or CameraManager.instance()
    devices = list(multi.devices.select_related("camera", "recording").all())
    statuses_seen: set[str] = set()
    errors: list[str] = []
    for link in devices:
        rec = link.recording
        if rec is None:
            link.status = MultiCameraSessionDevice.Status.FAILED
            link.error_message = link.error_message or "No recording attached."
            link.save(update_fields=["status", "error_message"])
            statuses_seen.add("failed")
            continue
        try:
            rec = stop_recording_session(rec, manager=manager)
            statuses_seen.add(rec.status)
            if rec.status == RecordingSession.Status.PARTIAL:
                errors.append(f"camera {link.camera_id}: partial")
            elif rec.status == RecordingSession.Status.FAILED:
                errors.append(f"camera {link.camera_id}: failed — {rec.error_message}")
        except Exception as exc:
            errors.append(f"camera {link.camera_id}: stop error {exc}")
            statuses_seen.add("failed")

    multi.finished_at = dj_tz.now()
    # Итоговый статус multi-session.
    # Status — TextChoices: значения совпадают со строками "completed"/"partial".
    if statuses_seen == {RecordingSession.Status.COMPLETED}:
        multi.status = MultiCameraSession.Status.COMPLETED
    elif statuses_seen & {RecordingSession.Status.PARTIAL, RecordingSession.Status.COMPLETED}:
        multi.status = MultiCameraSession.Status.PARTIAL
    else:
        multi.status = MultiCameraSession.Status.FAILED
    if errors:
        multi.error_message = " | ".join(errors)[:4000]
    multi.save(update_fields=["status", "finished_at", "error_message"])

    # Обновляем manifest финальным state.
    try:
        manifest = storage.read_multi_camera_manifest(multi.storage_prefix) or {}
        devices_summary = []
        for link in multi.devices.select_related("recording", "camera").all():
            rec = link.recording
            devices_summary.append({
                "camera_id": str(link.camera_id),
                "camera_kind": link.camera.kind,
                "recording_id": str(rec.id) if rec else None,
                "status": link.status,
                "start_offset_ms": link.start_offset_ms,
                "avg_frame_offset_ms": link.avg_frame_offset_ms,
                "frames_count": rec.frames_count if rec else 0,
                "duration_sec": rec.duration_sec if rec else None,
                "rgb_file": rec.rgb_file_path if rec else None,
                "depth_dir": rec.depth_dir_path if rec else None,
                "error": link.error_message,
            })
        manifest["devices"] = devices_summary
        manifest["status"] = multi.status
        manifest["finished_at"] = multi.finished_at.isoformat() if multi.finished_at else None
        manifest["errors"] = errors
        storage.write_multi_camera_manifest(multi.storage_prefix, manifest)
    except Exception as exc:
        logger.warning("multi-camera manifest finalize failed: %s", exc)
    return multi


__all__ = [
    "start_recording_session",
    "stop_recording_session",
    "cancel_recording_session",
    "start_multi_camera_session",
    "stop_multi_camera_session",
]
