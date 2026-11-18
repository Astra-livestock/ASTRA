"""
Storage layer для съёмки.

Отвечает за:
    1. Формирование детерминированных путей хранения (data/captures/{species}/...).
    2. Безопасный resolve относительных путей в абсолютные (защита от path traversal).
    3. Запись/чтение байтов в MEDIA_ROOT (или S3, если включён django-storages).
    4. Подсчёт SHA-256 и размера для метаданных.
    5. Опциональный экспорт PLY/PCD/NPY облаков точек.

Структура хранения:
    captures/
      {species_code}/
        {animal_id_or_'unknown'}/
          {session_id}/
            rgb/
              {capture_id}.png|jpg
            depth/
              {capture_id}.npy|png16
            point_maps/
              {capture_id}.png
            point_cloud_raw/
              {pointcloud_id}.ply
            point_cloud_reconstructed/
              {pointcloud_id}.ply
            masks/
              {capture_id}.png
            detections/
              {frame_index}.json
            metadata/
              session.json

    counting_sessions/
      {session_id}/
        frames/
        tracks/
        events/
        reports/

    health_assessments/
      {assessment_id}/
        source/
        evidence/
        reports/

Все возвращаемые пути — ОТНОСИТЕЛЬНЫЕ от MEDIA_ROOT/S3_BUCKET. Абсолютные пути
никогда не покидают этот модуль.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from django.conf import settings
from django.core.files import File
from django.core.files.storage import FileSystemStorage, default_storage
from django.utils.translation import gettext

# Множество допустимых символов в идентификаторе пути.
_SAFE_PATH_RE = re.compile(r"^[A-Za-z0-9_\-./]+$")


@dataclasses.dataclass
class StoredFile:
    """Результат записи файла в storage."""

    relative_path: str
    size_bytes: int
    sha256_hex: str
    mime_type: str = ""


# ---------------------------------------------------------------------------
# Path utilities
# ---------------------------------------------------------------------------
def safe_join(*parts: str) -> str:
    """
    Безопасно объединить части пути. Запрещает абсолютные пути, '..' и
    null-байты. Возвращает POSIX-стиль (`a/b/c`).

    Raises ValueError если любой компонент содержит небезопасные символы.
    """
    cleaned: list[str] = []
    for raw in parts:
        if raw is None:
            continue
        s = str(raw).strip().replace("\\", "/")
        if not s:
            continue
        if "\x00" in s:
            raise ValueError("Null byte in path component is forbidden.")
        if s.startswith("/"):
            raise ValueError(f"Absolute paths are not allowed: {s!r}")
        if any(p in ("..",) for p in s.split("/")):
            raise ValueError(f"Path traversal '..' is forbidden: {s!r}")
        if not _SAFE_PATH_RE.match(s):
            raise ValueError(f"Path component contains unsafe characters: {s!r}")
        cleaned.append(s.strip("/"))
    if not cleaned:
        return ""
    return str(PurePosixPath(*cleaned))


def resolve_absolute(relative_path: str) -> Path:
    """
    Превращает относительный путь в абсолютный под MEDIA_ROOT.
    Подтверждает, что результат остаётся внутри MEDIA_ROOT.

    Используется ТОЛЬКО для локального FS. Если default_storage — S3,
    лучше использовать default_storage.open() напрямую.
    """
    if not relative_path:
        raise ValueError("Empty relative_path.")
    media_root = Path(settings.MEDIA_ROOT).resolve()
    candidate = (media_root / relative_path).resolve()
    try:
        candidate.relative_to(media_root)
    except ValueError as exc:
        raise ValueError(f"Path escapes MEDIA_ROOT: {relative_path!r}") from exc
    return candidate


# ---------------------------------------------------------------------------
# Storage prefixes
# ---------------------------------------------------------------------------
def session_prefix(
    species_code: str | None,
    animal_id: uuid.UUID | str | None,
    session_id: uuid.UUID | str,
) -> str:
    """
    Префикс сессии съёмки. Возвращает `captures/{species}/{animal_or_unknown}/{session_id}`.
    """
    species_part = (species_code or "unknown").strip().lower() or "unknown"
    animal_part = str(animal_id) if animal_id else "unknown"
    return safe_join("captures", species_part, animal_part, str(session_id))


def capture_path(session_prefix_path: str, kind: str, capture_id: uuid.UUID | str, ext: str) -> str:
    """Путь к файлу снимка. kind ∈ {rgb, depth, point_maps, masks, detections, preview}."""
    kind_dir_map = {
        "rgb": "rgb",
        "depth": "depth",
        "point_map": "point_maps",
        "ir": "ir",
        "mask": "masks",
        "preview": "preview",
        "detection_overlay": "detections",
    }
    folder = kind_dir_map.get(kind, kind)
    ext_clean = ext.lstrip(".").lower()
    filename = f"{capture_id}.{ext_clean}"
    return safe_join(session_prefix_path, folder, filename)


def point_cloud_path(
    session_prefix_path: str,
    kind: str,
    pc_id: uuid.UUID | str,
    file_format: str,
) -> str:
    """Путь к облаку точек. kind ∈ {raw, reconstructed, downsampled, filtered, meshed}."""
    kind_dir_map = {
        "raw": "point_cloud_raw",
        "reconstructed": "point_cloud_reconstructed",
        "downsampled": "point_cloud_downsampled",
        "filtered": "point_cloud_filtered",
        "meshed": "point_cloud_meshed",
    }
    folder = kind_dir_map.get(kind, kind)
    ext = file_format.lower()
    filename = f"{pc_id}.{ext}"
    return safe_join(session_prefix_path, folder, filename)


def counting_session_prefix(session_id: uuid.UUID | str) -> str:
    return safe_join("counting_sessions", str(session_id))


def health_assessment_prefix(assessment_id: uuid.UUID | str) -> str:
    return safe_join("health_assessments", str(assessment_id))


def recording_prefix(recording_id: uuid.UUID | str) -> str:
    """Префикс recording-сессии: `recordings/{recording_id}`."""
    return safe_join("recordings", str(recording_id))


def multi_camera_session_prefix(multi_session_id: uuid.UUID | str) -> str:
    """Префикс multi-camera сессии: `multi_camera_sessions/{id}`."""
    return safe_join("multi_camera_sessions", str(multi_session_id))


def multi_camera_device_prefix(
    multi_session_id: uuid.UUID | str,
    camera_id: uuid.UUID | str,
) -> str:
    """
    Внутри multi-camera сессии у каждой камеры свой подкаталог:
        multi_camera_sessions/{ms_id}/devices/{camera_id}/
    """
    return safe_join(
        "multi_camera_sessions",
        str(multi_session_id),
        "devices",
        str(camera_id),
    )


# ---------------------------------------------------------------------------
# Read/write
# ---------------------------------------------------------------------------
def write_bytes(relative_path: str, data: bytes) -> StoredFile:
    """
    Записать данные в storage. Работает и с локальным FS, и с S3 (django-storages).
    """
    if not data:
        raise ValueError("Empty data.")
    # default_storage.save принимает ContentFile, но для байтов проще:
    from django.core.files.base import ContentFile

    sha = hashlib.sha256(data).hexdigest()
    size = len(data)

    # Если файл уже существует — Django storage добавит суффикс. Нам это
    # неудобно (имя содержит id), поэтому затираем явно.
    if default_storage.exists(relative_path):
        default_storage.delete(relative_path)

    saved_name = default_storage.save(relative_path, ContentFile(data))
    # default_storage может вернуть слегка другое имя (со слэшами от ОС).
    saved_normalized = saved_name.replace("\\", "/")
    return StoredFile(
        relative_path=saved_normalized,
        size_bytes=size,
        sha256_hex=sha,
    )


def read_bytes(relative_path: str) -> bytes:
    """Прочитать файл из storage. Возвращает bytes."""
    with default_storage.open(relative_path, "rb") as fh:
        return fh.read()


def file_exists(relative_path: str) -> bool:
    return default_storage.exists(relative_path)


def delete_file(relative_path: str) -> None:
    """Удаление файла. Использовать осторожно — снимки иммутабельны."""
    if default_storage.exists(relative_path):
        default_storage.delete(relative_path)


# ---------------------------------------------------------------------------
# PNG / NumPy helpers (легковесные, без обязательной зависимости от Pillow)
# ---------------------------------------------------------------------------
def encode_png(image_rgb_uint8) -> bytes:
    """
    Закодировать numpy.ndarray HxWxC uint8 в PNG. Использует Pillow (уже
    в requirements.txt).
    """
    from io import BytesIO

    from PIL import Image

    arr = image_rgb_uint8
    if arr.ndim == 3 and arr.shape[2] == 1:
        arr = arr[:, :, 0]
    if not (arr.ndim == 2 or (arr.ndim == 3 and arr.shape[2] in (3, 4))):
        raise ValueError(f"Unsupported array shape for PNG: {arr.shape}")
    # Режим определяется массивом: uint8 → L/RGB/RGBA, uint16 → I;16 (карта
    # глубины). Явный mode= в fromarray устарел и для uint16 в Pillow 13 запрещён.
    img = Image.fromarray(arr)
    buf = BytesIO()
    img.save(buf, format="PNG", optimize=False)
    return buf.getvalue()


def encode_png_depth(depth_meters_float32) -> bytes:
    """
    Закодировать карту глубины (float32, в метрах) в 16-bit PNG.
    Дискретизация: 1 единица = 1 мм. Диапазон 0..65.535 м.
    """
    import numpy as np

    arr = depth_meters_float32
    # Превращаем в millimeters uint16.
    mm = np.clip(arr * 1000.0, 0, 65535).astype(np.uint16)
    return encode_png(mm)


def encode_npy(array) -> bytes:
    """Сериализовать numpy.ndarray в NPY."""
    from io import BytesIO

    import numpy as np

    buf = BytesIO()
    np.save(buf, array, allow_pickle=False)
    return buf.getvalue()


def decode_npy(data: bytes):
    """Восстановить numpy.ndarray из NPY."""
    from io import BytesIO

    import numpy as np

    return np.load(BytesIO(data), allow_pickle=False)


# ---------------------------------------------------------------------------
# Point cloud serialization (PLY ASCII, без зависимости от open3d)
# ---------------------------------------------------------------------------
def encode_ply_ascii(points, colors=None, normals=None) -> bytes:
    """
    Сериализовать облако точек в PLY (ASCII).

    points  : numpy (N, 3) float32 — XYZ в метрах.
    colors  : numpy (N, 3) uint8   — RGB.
    normals : numpy (N, 3) float32 — нормали.

    Возвращает байты PLY. Не требует open3d/Open3D — работает на стоковом
    NumPy. open3d можно подключить как опциональный ускоритель.
    """
    import numpy as np

    pts = np.asarray(points, dtype=np.float32)
    if pts.ndim != 2 or pts.shape[1] != 3:
        raise ValueError(f"points must be (N,3), got {pts.shape}")

    n = pts.shape[0]
    has_color = colors is not None
    has_normal = normals is not None

    if has_color:
        cols = np.asarray(colors, dtype=np.uint8)
        if cols.shape != (n, 3):
            raise ValueError(f"colors must be ({n},3), got {cols.shape}")
    if has_normal:
        nrm = np.asarray(normals, dtype=np.float32)
        if nrm.shape != (n, 3):
            raise ValueError(f"normals must be ({n},3), got {nrm.shape}")

    header = ["ply", "format ascii 1.0", f"element vertex {n}"]
    header += ["property float x", "property float y", "property float z"]
    if has_normal:
        header += ["property float nx", "property float ny", "property float nz"]
    if has_color:
        header += ["property uchar red", "property uchar green", "property uchar blue"]
    header.append("end_header")

    lines = ["\n".join(header)]
    for i in range(n):
        x, y, z = pts[i]
        row = [f"{x:.6f}", f"{y:.6f}", f"{z:.6f}"]
        if has_normal:
            nx, ny, nz = nrm[i]
            row += [f"{nx:.6f}", f"{ny:.6f}", f"{nz:.6f}"]
        if has_color:
            r, g, b = cols[i]
            row += [str(int(r)), str(int(g)), str(int(b))]
        lines.append(" ".join(row))
    lines.append("")  # trailing newline
    return "\n".join(lines).encode("ascii")


def decode_ply_ascii(data: bytes):
    """
    Декодировать PLY ASCII. Возвращает (points, colors_or_None, normals_or_None).
    Для бинарного PLY → используйте decode_ply (универсальный) или open3d.
    """
    import numpy as np

    text = data.decode("ascii", errors="strict")
    lines = text.splitlines()

    if not lines or lines[0].strip().lower() != "ply":
        raise ValueError("Not a PLY file.")
    fmt_line = lines[1].strip().lower()
    if not fmt_line.startswith("format ascii"):
        raise ValueError("Only ASCII PLY supported.")

    properties: list[str] = []
    n_vertices = 0
    end_header_at = None
    for idx, line in enumerate(lines):
        s = line.strip()
        if s.startswith("element vertex"):
            n_vertices = int(s.split()[-1])
        elif s.startswith("property"):
            properties.append(s.split()[-1])
        elif s == "end_header":
            end_header_at = idx
            break
    if end_header_at is None:
        raise ValueError("Malformed PLY: no end_header.")

    body = lines[end_header_at + 1: end_header_at + 1 + n_vertices]
    rows = [r.split() for r in body if r.strip()]
    arr = np.array(rows, dtype=np.float64)

    col_idx = {name: i for i, name in enumerate(properties)}
    xyz = arr[:, [col_idx["x"], col_idx["y"], col_idx["z"]]].astype(np.float32)
    cols = None
    nrm = None
    if "red" in col_idx and "green" in col_idx and "blue" in col_idx:
        cols = arr[:, [col_idx["red"], col_idx["green"], col_idx["blue"]]].astype(np.uint8)
    if "nx" in col_idx and "ny" in col_idx and "nz" in col_idx:
        nrm = arr[:, [col_idx["nx"], col_idx["ny"], col_idx["nz"]]].astype(np.float32)
    return xyz, cols, nrm


def encode_ply_binary(points, colors=None, normals=None) -> bytes:
    """
    Сериализовать облако точек в PLY (little-endian binary).

    points  : numpy (N, 3) float32 — XYZ.
    colors  : numpy (N, 3) uint8   — RGB (опционально).
    normals : numpy (N, 3) float32 — нормали (опционально).

    Бинарный PLY в 5-10 раз меньше ASCII при том же количестве точек.
    Header — ASCII; body — сырые little-endian байты согласно объявленным
    properties в header.
    """
    import numpy as np

    pts = np.asarray(points, dtype=np.float32)
    if pts.ndim != 2 or pts.shape[1] != 3:
        raise ValueError(f"points must be (N,3), got {pts.shape}")
    pts = np.ascontiguousarray(pts.astype("<f4"))
    n = pts.shape[0]

    has_color = colors is not None
    has_normal = normals is not None
    if has_color:
        cols = np.ascontiguousarray(np.asarray(colors, dtype=np.uint8))
        if cols.shape != (n, 3):
            raise ValueError(f"colors must be ({n},3), got {cols.shape}")
    if has_normal:
        nrm = np.ascontiguousarray(np.asarray(normals, dtype="<f4"))
        if nrm.shape != (n, 3):
            raise ValueError(f"normals must be ({n},3), got {nrm.shape}")

    header = ["ply", "format binary_little_endian 1.0", f"element vertex {n}"]
    header += ["property float x", "property float y", "property float z"]
    if has_normal:
        header += ["property float nx", "property float ny", "property float nz"]
    if has_color:
        header += ["property uchar red", "property uchar green", "property uchar blue"]
    header.append("end_header")
    header_bytes = ("\n".join(header) + "\n").encode("ascii")

    # Собираем структурированный numpy array по dtype, чтобы байты шли подряд.
    # Это работает быстрее, чем поэлементная сериализация.
    dtype_fields: list[tuple] = [
        ("x", "<f4"), ("y", "<f4"), ("z", "<f4"),
    ]
    if has_normal:
        dtype_fields += [("nx", "<f4"), ("ny", "<f4"), ("nz", "<f4")]
    if has_color:
        dtype_fields += [("red", "u1"), ("green", "u1"), ("blue", "u1")]
    struct_arr = np.empty(n, dtype=dtype_fields)
    struct_arr["x"] = pts[:, 0]
    struct_arr["y"] = pts[:, 1]
    struct_arr["z"] = pts[:, 2]
    if has_normal:
        struct_arr["nx"] = nrm[:, 0]
        struct_arr["ny"] = nrm[:, 1]
        struct_arr["nz"] = nrm[:, 2]
    if has_color:
        struct_arr["red"] = cols[:, 0]
        struct_arr["green"] = cols[:, 1]
        struct_arr["blue"] = cols[:, 2]
    return header_bytes + struct_arr.tobytes()


def decode_ply_binary(data: bytes):
    """
    Декодировать PLY (binary little-endian). Возвращает (points, colors_or_None, normals_or_None).
    """
    import numpy as np

    # Найти границу header'а (\nend_header\n).
    header_end_marker = b"\nend_header\n"
    header_end = data.find(header_end_marker)
    if header_end < 0:
        # Может быть с \r\n.
        header_end_marker = b"\nend_header\r\n"
        header_end = data.find(header_end_marker)
    if header_end < 0:
        raise ValueError("Malformed PLY binary: no end_header.")
    header_text = data[: header_end].decode("ascii", errors="strict")
    body_start = header_end + len(header_end_marker)

    lines = header_text.splitlines()
    if not lines or lines[0].strip().lower() != "ply":
        raise ValueError("Not a PLY file.")
    fmt_line = lines[1].strip().lower()
    if "binary_little_endian" not in fmt_line:
        raise ValueError(f"Only binary_little_endian PLY supported here, got {fmt_line!r}")

    properties: list[tuple[str, str]] = []  # (name, dtype-str)
    n_vertices = 0
    dtype_map = {
        "char": "i1", "uchar": "u1", "short": "<i2", "ushort": "<u2",
        "int": "<i4", "uint": "<u4", "float": "<f4", "double": "<f8",
    }
    for s in lines:
        s = s.strip()
        if s.startswith("element vertex"):
            n_vertices = int(s.split()[-1])
        elif s.startswith("property") and not s.startswith("property list"):
            tokens = s.split()
            # property <type> <name>
            _, type_name, prop_name = tokens[0], tokens[1], tokens[2]
            prop_dtype = dtype_map.get(type_name)
            if prop_dtype is None:
                raise ValueError(f"Unsupported PLY property type: {type_name}")
            properties.append((prop_name, prop_dtype))

    dtype = np.dtype([(name, t) for name, t in properties])
    body = np.frombuffer(data[body_start:], dtype=dtype, count=n_vertices)

    xyz = np.stack([body["x"], body["y"], body["z"]], axis=-1).astype(np.float32)
    cols = None
    nrm = None
    names = body.dtype.names or ()
    if all(c in names for c in ("red", "green", "blue")):
        cols = np.stack([body["red"], body["green"], body["blue"]], axis=-1).astype(np.uint8)
    if all(c in names for c in ("nx", "ny", "nz")):
        nrm = np.stack([body["nx"], body["ny"], body["nz"]], axis=-1).astype(np.float32)
    return xyz, cols, nrm


def decode_ply(data: bytes):
    """
    Универсальный PLY-декодер (детектирует ascii/binary по второй строке header'а).
    Возвращает (points, colors_or_None, normals_or_None).
    """
    # Берём первые 512 байт для определения формата.
    head = data[:512].decode("ascii", errors="ignore").lower()
    if "binary_little_endian" in head:
        return decode_ply_binary(data)
    if "format ascii" in head:
        return decode_ply_ascii(data)
    raise ValueError("Cannot detect PLY format (header missing or unsupported).")


def encode_xyz(points, colors=None) -> bytes:
    """
    Сериализовать облако точек в XYZ-формат (text, по строке на точку).
    Каждая строка: "x y z" или "x y z r g b" (если colors).
    """
    import numpy as np

    pts = np.asarray(points, dtype=np.float32)
    if pts.ndim != 2 or pts.shape[1] != 3:
        raise ValueError(f"points must be (N,3), got {pts.shape}")
    if colors is not None:
        cols = np.asarray(colors, dtype=np.uint8)
        if cols.shape != pts.shape:
            raise ValueError(f"colors must match points, got {cols.shape} vs {pts.shape}")
        rows = []
        for (x, y, z), (r, g, b) in zip(pts.tolist(), cols.tolist(), strict=True):
            rows.append(f"{x:.6f} {y:.6f} {z:.6f} {int(r)} {int(g)} {int(b)}")
        return ("\n".join(rows) + "\n").encode("ascii")
    rows = [f"{x:.6f} {y:.6f} {z:.6f}" for (x, y, z) in pts]
    return ("\n".join(rows) + "\n").encode("ascii")


def decode_xyz(data: bytes):
    """Декодировать XYZ-формат. Возвращает (points, colors_or_None)."""
    import numpy as np

    text = data.decode("ascii", errors="strict")
    rows = [r.split() for r in text.splitlines() if r.strip()]
    if not rows:
        return np.zeros((0, 3), dtype=np.float32), None
    arr = np.array(rows, dtype=np.float64)
    pts = arr[:, :3].astype(np.float32)
    cols = None
    if arr.shape[1] >= 6:
        cols = arr[:, 3:6].astype(np.uint8)
    return pts, cols


# ---------------------------------------------------------------------------
# JSON metadata helpers
# ---------------------------------------------------------------------------
def write_session_metadata(session_prefix_path: str, metadata: dict) -> StoredFile:
    """Сохранить metadata/session.json для сессии съёмки."""
    rel = safe_join(session_prefix_path, "metadata", "session.json")
    payload = dict(metadata)
    payload.setdefault("written_at", datetime.now(UTC).isoformat())
    return write_bytes(rel, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))


def write_capture_metadata(session_prefix_path: str, capture_id: uuid.UUID | str, metadata: dict) -> StoredFile:
    """Сохранить metadata/{capture_id}.json."""
    rel = safe_join(session_prefix_path, "metadata", f"{capture_id}.json")
    return write_bytes(rel, json.dumps(metadata, ensure_ascii=False, indent=2).encode("utf-8"))


def write_recording_manifest(
    recording_prefix_path: str,
    manifest: dict,
) -> StoredFile:
    """Сохранить manifest.json для recording-сессии."""
    rel = safe_join(recording_prefix_path, "manifest.json")
    payload = dict(manifest)
    payload.setdefault("written_at", datetime.now(UTC).isoformat())
    return write_bytes(rel, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))


def read_recording_manifest(recording_prefix_path: str) -> dict | None:
    """Прочитать manifest.json. Возвращает None если файла нет."""
    rel = safe_join(recording_prefix_path, "manifest.json")
    if not default_storage.exists(rel):
        return None
    raw = read_bytes(rel)
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return None


def write_multi_camera_manifest(
    multi_session_prefix_path: str,
    manifest: dict,
) -> StoredFile:
    """
    Сохранить manifest.json для multi-camera сессии.

    Структура manifest:
        {
            "multi_session_id": str,
            "started_at": ISO-8601 UTC,
            "finished_at": ISO-8601 UTC,
            "status": "running|completed|partial|failed",
            "sync_mode": "software|hardware|none",
            "devices": [
                {
                    "camera_id": str,
                    "kind": str,
                    "recording_id": str,
                    "start_offset_ms": float,
                    "status": str,
                    "rgb_file": str,
                    "depth_dir": str,
                    "frames_count": int
                },
                ...
            ],
            "errors": [...],
        }
    """
    rel = safe_join(multi_session_prefix_path, "manifest.json")
    payload = dict(manifest)
    payload.setdefault("written_at", datetime.now(UTC).isoformat())
    return write_bytes(rel, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))


def read_multi_camera_manifest(multi_session_prefix_path: str) -> dict | None:
    rel = safe_join(multi_session_prefix_path, "manifest.json")
    if not default_storage.exists(rel):
        return None
    raw = read_bytes(rel)
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return None


def is_local_storage() -> bool:
    """Файлы хранятся на диске сервера (FileSystemStorage), а не в S3.

    default_storage — ленивая обёртка DefaultStorage: имя её типа не говорит о
    настоящем хранилище, а isinstance проверяет обёрнутый объект.
    """
    return isinstance(default_storage, FileSystemStorage)


def recording_staging_root() -> Path:
    """Локальная папка, куда пишет запись при S3, до выгрузки в хранилище."""
    return Path(settings.MEDIA_ROOT) / ".recording_staging"


def absolute_path_for_recorder(recording_prefix_path: str) -> str:
    """
    Абсолютный путь папки, в которую GenericRecordingWorker пишет файлы
    напрямую (минуя default_storage).

    Локальное хранилище — сразу папка записи под MEDIA_ROOT. S3 — локальная
    промежуточная папка; после остановки ingest_recording_files_into_storage
    выгружает файлы и проверяет их наличие и размер.
    """
    if is_local_storage():
        p = resolve_absolute(recording_prefix_path)
    else:
        root = recording_staging_root().resolve()
        p = (root / safe_join(recording_prefix_path)).resolve()
        p.relative_to(root)  # ValueError, если путь выходит за пределы папки
    p.mkdir(parents=True, exist_ok=True)
    return str(p)


class RecordingUploadError(OSError):
    """Файл записи не выгружен в хранилище или выгружен не полностью."""


def ingest_recording_files_into_storage(
    local_dir: str | Path,
    recording_prefix_path: str,
) -> dict:
    """
    После остановки записи переносит файлы из local_dir в default_storage.

    Локальное хранилище — файлы уже на месте, фиксируются имена. S3 — каждый
    файл выгружается и проверяется (объект есть, размер совпадает); иначе
    RecordingUploadError, а локальные файлы остаются для повтора. Повтор не
    дублирует файлы: объект с тем же размером пропускается. После успешной
    выгрузки локальная папка удаляется.

    Возвращает dict {filename: relative_path_in_storage}.
    """
    src = Path(local_dir)
    if not src.exists():
        return {}
    local = is_local_storage()

    out: dict[str, str] = {}
    for path in sorted(src.rglob("*")):
        if path.is_dir():
            continue
        rel_in_src = path.relative_to(src).as_posix()
        rel_target = safe_join(recording_prefix_path, rel_in_src)
        out[rel_in_src] = rel_target
        if local:
            continue
        size = path.stat().st_size
        if default_storage.exists(rel_target):
            if default_storage.size(rel_target) == size:
                continue
            default_storage.delete(rel_target)
        with path.open("rb") as fh:
            saved = default_storage.save(rel_target, File(fh)).replace("\\", "/")
        if saved != rel_target or not default_storage.exists(rel_target) or default_storage.size(rel_target) != size:
            raise RecordingUploadError(gettext("Файл {name} не выгружен в хранилище полностью.").format(name=rel_target))
    if not local:
        shutil.rmtree(src, ignore_errors=True)
    return out


# ---------------------------------------------------------------------------
# House-keeping
# ---------------------------------------------------------------------------
def ensure_local_media_dirs() -> None:
    """
    Создать дефолтные подкаталоги в MEDIA_ROOT, если файловое хранилище — локальное.
    Игнорируется на S3 — там префиксы создаются на лету.
    """
    if not is_local_storage():
        return
    media_root = Path(settings.MEDIA_ROOT)
    for sub in (
        "captures",
        "counting_sessions",
        "health_assessments",
        "models",
        "recordings",
        "multi_camera_sessions",
    ):
        (media_root / sub).mkdir(parents=True, exist_ok=True)


def file_url(relative_path: str) -> str | None:
    """Public URL (если backend поддерживает). Иначе None — UI должен скачать через API."""
    try:
        return default_storage.url(relative_path)
    except (NotImplementedError, ValueError):
        return None
    except Exception:  # pragma: no cover - storage-specific
        return None


# Для удобного importа в тестах / адаптерах:
__all__ = [
    "StoredFile",
    "safe_join",
    "resolve_absolute",
    "session_prefix",
    "capture_path",
    "point_cloud_path",
    "counting_session_prefix",
    "health_assessment_prefix",
    "recording_prefix",
    "multi_camera_session_prefix",
    "multi_camera_device_prefix",
    "write_bytes",
    "read_bytes",
    "file_exists",
    "delete_file",
    "encode_png",
    "encode_png_depth",
    "encode_npy",
    "decode_npy",
    "encode_ply_ascii",
    "decode_ply_ascii",
    "encode_ply_binary",
    "decode_ply_binary",
    "decode_ply",
    "encode_xyz",
    "decode_xyz",
    "write_session_metadata",
    "write_capture_metadata",
    "write_recording_manifest",
    "read_recording_manifest",
    "write_multi_camera_manifest",
    "read_multi_camera_manifest",
    "is_local_storage",
    "recording_staging_root",
    "absolute_path_for_recorder",
    "RecordingUploadError",
    "ingest_recording_files_into_storage",
    "ensure_local_media_dirs",
    "file_url",
]
