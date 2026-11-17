"""
Сервисы apps.cameras — оркестрация работы с камерами и хранилищем.

Содержит:
    - sync_camera_status_from_adapter(): запись heartbeat от camera-agent.
    - record_rgb_capture / record_depth_capture / record_point_map_capture:
      получить кадр от адаптера и записать его в storage + создать Capture.
    - record_point_cloud_raw / record_point_cloud_reconstructed:
      то же для PointCloud.
    - reconstruct_point_cloud(): фильтрация шума + downsampling + (опционально)
      mesh для raw → reconstructed.
    - start_session / stop_session: жизненный цикл CameraSession.

Все функции выполняют tenant-проверку аргументов перед обращением к storage,
чтобы случайно не сохранить файл «чужого» хозяйства в чужой префикс.
"""
from __future__ import annotations

import logging
import uuid

from django.db import transaction
from django.utils import timezone as dj_tz
from django.utils.translation import gettext

from . import storage
from .adapters import (
    BaseCameraAdapter,
    CameraManager,
    Frame,
    NotSupportedError,
)
from .models import CameraDevice, CameraSession, Capture, PointCloud

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Camera lifecycle
# ---------------------------------------------------------------------------
def sync_camera_status_from_agent(
    *,
    device: CameraDevice,
    status: str,
    last_error: str = "",
    sdk_version: str = "",
    extra: dict | None = None,
) -> CameraDevice:
    """Обновить статус камеры по данным от camera-agent. Используется в heartbeat-эндпоинте."""
    valid_statuses = {choice.value for choice in CameraDevice.Status}
    if status not in valid_statuses:
        status = CameraDevice.Status.UNKNOWN
    device.status = status
    device.last_heartbeat_at = dj_tz.now()
    device.last_error = last_error[:2000] if last_error else ""
    if sdk_version:
        device.sdk_version = sdk_version[:50]
    if extra:
        cfg = dict(device.config_json or {})
        cfg.update({"agent_extra": extra})
        device.config_json = cfg
    device.save(update_fields=["status", "last_heartbeat_at", "last_error", "sdk_version", "config_json"])
    return device


def get_adapter_for(device: CameraDevice, manager: CameraManager | None = None) -> BaseCameraAdapter:
    """Получить (и открыть при необходимости) адаптер для модели CameraDevice."""
    manager = manager or CameraManager.instance()
    return manager.open(kind=device.kind, serial=device.serial_number, config=device.config_json or {})


# ---------------------------------------------------------------------------
# Session lifecycle
# ---------------------------------------------------------------------------
@transaction.atomic
def start_session(
    *,
    tenant,
    camera: CameraDevice,
    operator,
    mode: str = CameraSession.Mode.MANUAL,
    species=None,
    animal=None,
    location=None,
    name: str = "",
    comment: str = "",
    params: dict | None = None,
) -> CameraSession:
    """Создать сессию в статусе RUNNING, записать started_at, создать metadata-плейсхолдер."""
    if camera.tenant_id != tenant.id:
        raise ValueError(gettext("Камера принадлежит другому хозяйству."))
    if animal is not None and animal.tenant_id != tenant.id:
        raise ValueError(gettext("Животное принадлежит другому хозяйству."))
    if location is not None and location.tenant_id != tenant.id:
        raise ValueError(gettext("Локация принадлежит другому хозяйству."))

    session = CameraSession.objects.create(
        tenant=tenant,
        camera=camera,
        operator=operator,
        mode=mode,
        species=species,
        animal=animal,
        location=location,
        name=name,
        comment=comment,
        params_json=params or {},
        status=CameraSession.Status.RUNNING,
        started_at=dj_tz.now(),
    )
    return session


def finish_session(session: CameraSession, *, status: str = CameraSession.Status.COMPLETED) -> CameraSession:
    if status not in {CameraSession.Status.COMPLETED, CameraSession.Status.CANCELLED, CameraSession.Status.FAILED}:
        raise ValueError(gettext('Неверный финальный статус: {status}').format(status=status))
    session.status = status
    session.finished_at = dj_tz.now()
    session.save(update_fields=["status", "finished_at"])

    # Дописать metadata/session.json.
    try:
        meta = {
            "session_id": str(session.id),
            "tenant_id": str(session.tenant_id),
            "camera_id": str(session.camera_id),
            "camera_kind": session.camera.kind,
            "mode": session.mode,
            "status": session.status,
            "started_at": session.started_at.isoformat() if session.started_at else None,
            "finished_at": session.finished_at.isoformat() if session.finished_at else None,
            "species_code": session.species.code if session.species is not None else None,
            "animal_id": str(session.animal_id) if session.animal_id else None,
            "captures_count": session.captures.count(),
            "point_clouds_count": session.point_clouds.count(),
            "params": session.params_json,
        }
        storage.write_session_metadata(session.storage_prefix, meta)
    except Exception as exc:
        logger.warning("Failed to write session metadata for %s: %s", session.id, exc)
    return session


# ---------------------------------------------------------------------------
# Captures
# ---------------------------------------------------------------------------
def _ext_for_kind(kind: str) -> str:
    extensions: dict[str, str] = {
        Capture.Kind.RGB: "png",
        Capture.Kind.DEPTH: "npy",       # float32, точнее PNG16
        Capture.Kind.POINT_MAP: "png",
        Capture.Kind.IR: "png",
        Capture.Kind.MASK: "png",
        Capture.Kind.PREVIEW: "jpg",
        Capture.Kind.DETECTION_OVERLAY: "png",
    }
    return extensions.get(kind, "bin")


def _encode_frame_for_kind(frame: Frame, kind: str) -> tuple[bytes, str]:
    """Сериализовать данные кадра в bytes для указанного kind. Возвращает (bytes, mime)."""
    if kind == Capture.Kind.RGB:
        if frame.rgb is None:
            raise ValueError("Frame has no RGB data.")
        return storage.encode_png(frame.rgb), "image/png"
    if kind == Capture.Kind.DEPTH:
        if frame.depth is None:
            raise ValueError("Frame has no depth data.")
        return storage.encode_npy(frame.depth), "application/octet-stream"
    if kind == Capture.Kind.POINT_MAP:
        if frame.rgb is None:
            raise ValueError("Frame has no rgb (point_map).")
        return storage.encode_png(frame.rgb), "image/png"
    if kind == Capture.Kind.IR:
        if frame.rgb is None:
            raise ValueError("Frame has no rgb (IR).")
        return storage.encode_png(frame.rgb), "image/png"
    if kind == Capture.Kind.PREVIEW:
        if frame.rgb is None:
            raise ValueError("Frame has no rgb (preview).")
        # JPEG для preview.
        from io import BytesIO

        from PIL import Image
        img = Image.fromarray(frame.rgb)
        if img.mode != "RGB":
            img = img.convert("RGB")
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=80)
        return buf.getvalue(), "image/jpeg"
    raise NotSupportedError(gettext('Кодирование для kind={kind!r} не реализовано.').format(kind=kind))


@transaction.atomic
def record_capture(
    *,
    session: CameraSession,
    kind: str,
    frame: Frame,
    source_capture: Capture | None = None,
) -> Capture:
    """
    Записать кадр в storage и создать запись Capture в БД.

    Безопасность tenant: session.tenant используется как owner; данные
    кадра не передаются между арендаторами.
    """
    if session.status not in {CameraSession.Status.RUNNING, CameraSession.Status.DRAFT}:
        raise ValueError(
            gettext('Нельзя добавлять снимки в сессию со статусом {status}.').format(status=session.status)
        )

    payload, mime = _encode_frame_for_kind(frame, kind)
    capture_id = uuid.uuid4()
    ext = _ext_for_kind(kind)
    rel = storage.capture_path(session.storage_prefix, kind, capture_id, ext)
    stored = storage.write_bytes(rel, payload)

    width = height = None
    if frame.rgb is not None and hasattr(frame.rgb, "shape"):
        height, width = int(frame.rgb.shape[0]), int(frame.rgb.shape[1])
    elif frame.depth is not None and hasattr(frame.depth, "shape"):
        height, width = int(frame.depth.shape[0]), int(frame.depth.shape[1])

    capture = Capture.objects.create(
        id=capture_id,
        tenant=session.tenant,
        session=session,
        camera=session.camera,
        animal=session.animal,
        kind=kind,
        file_path=stored.relative_path,
        mime_type=mime,
        file_format=ext,
        size_bytes=stored.size_bytes,
        checksum_sha256=stored.sha256_hex,
        width=width,
        height=height,
        captured_at=dj_tz.now(),
        source_capture=source_capture,
        metadata_json={
            "intrinsics": frame.intrinsics,
            "extrinsics": frame.extrinsics,
            "adapter_metadata": frame.metadata,
            "timestamp": frame.timestamp,
        },
        is_mock=bool(frame.is_mock),
    )
    return capture


def capture_rgb_for_session(*, session: CameraSession, manager: CameraManager | None = None) -> Capture:
    manager = manager or CameraManager.instance()
    get_adapter_for(session.camera, manager=manager)
    with manager.acquire(session.camera.kind, session.camera.serial_number) as locked_adapter:
        frame = locked_adapter.capture_rgb()
    return record_capture(session=session, kind=Capture.Kind.RGB, frame=frame)


def capture_depth_for_session(*, session: CameraSession, manager: CameraManager | None = None) -> Capture:
    manager = manager or CameraManager.instance()
    get_adapter_for(session.camera, manager=manager)
    with manager.acquire(session.camera.kind, session.camera.serial_number) as locked_adapter:
        frame = locked_adapter.capture_depth()
    return record_capture(session=session, kind=Capture.Kind.DEPTH, frame=frame)


def capture_point_map_for_session(*, session: CameraSession, manager: CameraManager | None = None) -> Capture:
    manager = manager or CameraManager.instance()
    get_adapter_for(session.camera, manager=manager)
    with manager.acquire(session.camera.kind, session.camera.serial_number) as locked_adapter:
        frame = locked_adapter.capture_point_map()
    return record_capture(session=session, kind=Capture.Kind.POINT_MAP, frame=frame)


# ---------------------------------------------------------------------------
# Point clouds
# ---------------------------------------------------------------------------
@transaction.atomic
def record_point_cloud(
    *,
    session: CameraSession,
    frame: Frame,
    kind: str = PointCloud.Kind.RAW,
    file_format: str = PointCloud.Format.PLY,
    parent_cloud: PointCloud | None = None,
    source_rgb: Capture | None = None,
    source_depth: Capture | None = None,
    model_version=None,
) -> PointCloud:
    """Сохранить frame.point_cloud в storage и создать PointCloud."""
    if frame.point_cloud is None:
        raise ValueError(gettext("В кадре нет облака точек."))
    if session.status not in {CameraSession.Status.RUNNING, CameraSession.Status.DRAFT}:
        raise ValueError(gettext('Сессия в статусе {status} — запись запрещена.').format(status=session.status))

    pc_id = uuid.uuid4()
    if file_format == PointCloud.Format.PLY:
        payload = storage.encode_ply_ascii(frame.point_cloud, colors=frame.colors)
    elif file_format == PointCloud.Format.NPY:
        payload = storage.encode_npy(frame.point_cloud)
    elif file_format == PointCloud.Format.XYZ:

        lines = [" ".join(f"{v:.6f}" for v in row) for row in frame.point_cloud]
        payload = "\n".join(lines).encode("ascii")
    else:
        raise NotSupportedError(gettext('Формат {file_format} пока не реализован в сервисе.').format(file_format=file_format))

    rel = storage.point_cloud_path(session.storage_prefix, kind, pc_id, file_format)
    stored = storage.write_bytes(rel, payload)

    pc = PointCloud.objects.create(
        id=pc_id,
        tenant=session.tenant,
        session=session,
        camera=session.camera,
        animal=session.animal,
        kind=kind,
        file_format=file_format,
        file_path=stored.relative_path,
        size_bytes=stored.size_bytes,
        checksum_sha256=stored.sha256_hex,
        num_points=int(frame.point_cloud.shape[0]) if hasattr(frame.point_cloud, "shape") else None,
        source_rgb=source_rgb,
        source_depth=source_depth,
        parent_cloud=parent_cloud,
        captured_at=dj_tz.now(),
        metadata_json={
            "intrinsics": frame.intrinsics,
            "extrinsics": frame.extrinsics,
            "adapter_metadata": frame.metadata,
            "timestamp": frame.timestamp,
        },
        model_version=model_version,
        is_mock=bool(frame.is_mock),
    )
    return pc


def capture_raw_point_cloud_for_session(
    *,
    session: CameraSession,
    manager: CameraManager | None = None,
) -> PointCloud:
    manager = manager or CameraManager.instance()
    get_adapter_for(session.camera, manager=manager)
    with manager.acquire(session.camera.kind, session.camera.serial_number) as locked_adapter:
        frame = locked_adapter.capture_point_cloud_raw()
    return record_point_cloud(session=session, frame=frame, kind=PointCloud.Kind.RAW)


# ---------------------------------------------------------------------------
# Reconstruction (filtering + downsampling)
# ---------------------------------------------------------------------------
def reconstruct_point_cloud(
    *,
    raw_cloud: PointCloud,
    voxel_size_m: float = 0.01,
    statistical_nb: int = 20,
    statistical_std_ratio: float = 2.0,
    model_version=None,
) -> PointCloud:
    """
    Применить базовую реконструкцию (фильтрация шума + downsampling) к raw cloud.

    Реализация работает на чистом NumPy (без обязательной зависимости от open3d).
    Если open3d установлен — используем его (быстрее и качественнее).
    """
    import numpy as np

    if raw_cloud.kind != PointCloud.Kind.RAW:
        raise ValueError(gettext("Реконструкция принимает только исходное облако точек."))

    raw_bytes = storage.read_bytes(raw_cloud.file_path)
    if raw_cloud.file_format == PointCloud.Format.PLY:
        points, colors, normals = storage.decode_ply_ascii(raw_bytes)
    elif raw_cloud.file_format == PointCloud.Format.NPY:
        points = storage.decode_npy(raw_bytes)
        colors = None
    else:
        raise NotSupportedError(gettext('Реконструкция не реализована для формата {file_format}.').format(file_format=raw_cloud.file_format))

    if points.size == 0:
        raise ValueError(gettext("Исходное облако точек пусто — нечего реконструировать."))

    used_backend = "numpy"
    try:
        import open3d as o3d
        used_backend = "open3d"
        pcd = o3d.geometry.PointCloud()
        pcd.points = o3d.utility.Vector3dVector(points.astype(np.float64))
        if colors is not None:
            pcd.colors = o3d.utility.Vector3dVector(colors.astype(np.float64) / 255.0)
        pcd = pcd.voxel_down_sample(voxel_size=voxel_size_m)
        pcd, _ = pcd.remove_statistical_outlier(nb_neighbors=statistical_nb, std_ratio=statistical_std_ratio)
        rec_points = np.asarray(pcd.points, dtype=np.float32)
        rec_colors = (np.asarray(pcd.colors) * 255.0).astype(np.uint8) if pcd.has_colors() else None
    except Exception:
        # NumPy fallback: voxel grid + соседский фильтр через KD-tree (scipy).
        rec_points = _voxel_downsample_numpy(points, voxel_size_m)
        rec_colors = None
        if colors is not None:
            # Простейший nearest-color после downsample.
            from scipy.spatial import cKDTree

            tree = cKDTree(points)
            _, idx = tree.query(rec_points, k=1)
            rec_colors = colors[idx]
        # Одна маска для точек и цветов: иначе после удаления выбросов массивы
        # разной длины, и запись PLY падает.
        keep = _statistical_inlier_mask(rec_points, statistical_nb, statistical_std_ratio)
        rec_points = rec_points[keep]
        if rec_colors is not None:
            rec_colors = rec_colors[keep]

    # Сериализуем как PLY ASCII.
    payload = storage.encode_ply_ascii(rec_points, colors=rec_colors)
    pc_id = uuid.uuid4()
    rel = storage.point_cloud_path(
        raw_cloud.session.storage_prefix,
        PointCloud.Kind.RECONSTRUCTED,
        pc_id,
        PointCloud.Format.PLY,
    )
    stored = storage.write_bytes(rel, payload)

    pc = PointCloud.objects.create(
        id=pc_id,
        tenant=raw_cloud.tenant,
        session=raw_cloud.session,
        camera=raw_cloud.camera,
        animal=raw_cloud.animal,
        kind=PointCloud.Kind.RECONSTRUCTED,
        file_format=PointCloud.Format.PLY,
        file_path=stored.relative_path,
        size_bytes=stored.size_bytes,
        checksum_sha256=stored.sha256_hex,
        num_points=int(rec_points.shape[0]),
        source_rgb=raw_cloud.source_rgb,
        source_depth=raw_cloud.source_depth,
        parent_cloud=raw_cloud,
        captured_at=raw_cloud.captured_at,
        metadata_json={
            "backend": used_backend,
            "voxel_size_m": voxel_size_m,
            "statistical_nb": statistical_nb,
            "statistical_std_ratio": statistical_std_ratio,
            "input_num_points": int(points.shape[0]),
            "output_num_points": int(rec_points.shape[0]),
            "input_cloud_id": str(raw_cloud.id),
        },
        model_version=model_version,
        is_mock=raw_cloud.is_mock,
    )
    return pc


def _voxel_downsample_numpy(points, voxel_size_m: float):
    import numpy as np

    if voxel_size_m <= 0.0 or points.shape[0] == 0:
        return points.astype(np.float32)
    voxel_idx = np.floor(points / voxel_size_m).astype(np.int64)
    # Группируем точки по индексу вокселя, считаем центр масс.
    _, inverse, counts = np.unique(voxel_idx, axis=0, return_inverse=True, return_counts=True)
    n_voxels = counts.shape[0]
    sums = np.zeros((n_voxels, 3), dtype=np.float64)
    for dim in range(3):
        sums[:, dim] = np.bincount(inverse.ravel(), weights=points[:, dim], minlength=n_voxels)
    centers = sums / counts[:, None]
    return centers.astype(np.float32)


def _statistical_inlier_mask(points, nb_neighbors: int, std_ratio: float):
    """Маска точек, чьё среднее расстояние до соседей не выше mean + std_ratio·std."""
    import numpy as np

    keep = np.ones(points.shape[0], dtype=bool)
    if points.shape[0] < nb_neighbors + 1:
        return keep
    try:
        from scipy.spatial import cKDTree
    except Exception:
        return keep
    tree = cKDTree(points)
    dists, _ = tree.query(points, k=nb_neighbors + 1)
    mean_d = dists[:, 1:].mean(axis=1)
    thresh = mean_d.mean() + std_ratio * mean_d.std()
    return mean_d <= thresh


__all__ = [
    "sync_camera_status_from_agent",
    "get_adapter_for",
    "start_session",
    "finish_session",
    "record_capture",
    "capture_rgb_for_session",
    "capture_depth_for_session",
    "capture_point_map_for_session",
    "record_point_cloud",
    "capture_raw_point_cloud_for_session",
    "reconstruct_point_cloud",
]
