#!/usr/bin/env python
"""
fetch_eval_datasets.py — открытые наборы данных для оценки подсчёта овец.

Скачивает с Zenodo наборы, перечисленные в docs/DATASETS.md, проверяет MD5
каждого файла по суммам, зафиксированным в этом скрипте (а не только по
ответу API), выводит SHA-256 и распаковывает архивы в data/external/<набор>/.
Рядом с файлами пишется SOURCE.json: DOI, лицензия, дата скачивания, суммы.

Только стандартная библиотека.

Использование:
    python scripts/fetch_eval_datasets.py                      # все наборы
    python scripts/fetch_eval_datasets.py --dataset icaerus-sheep-gate
    python scripts/fetch_eval_datasets.py --verify-only        # без сети
    python scripts/fetch_eval_datasets.py --out D:/data/external
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.request import Request, urlopen

logger = logging.getLogger("fetch_eval_datasets")

API = "https://zenodo.org/api/records/{record}"
USER_AGENT = "ASTRA-Dataset-Fetcher/1.0"
CHUNK = 1024 * 1024
DEFAULT_TIMEOUT = 120.0
DEFAULT_OUT = Path(__file__).resolve().parent.parent / "data" / "external"


@dataclass(frozen=True)
class RemoteFile:
    key: str
    md5: str
    size: int


@dataclass(frozen=True)
class Dataset:
    name: str
    record: int
    doi: str
    license: str
    title: str
    files: tuple[RemoteFile, ...]
    # Архивы, которые распаковываются в каталог набора после проверки суммы
    extract: tuple[str, ...] = field(default=())


DATASETS: dict[str, Dataset] = {
    d.name: d
    for d in (
        Dataset(
            name="icaerus-sheep-gate",
            record=12094356,
            doi="10.5281/zenodo.12094356",
            license="cc-by-4.0",
            title="Drone videos and their annotations of passing sheep (for counting purpose)",
            files=(RemoteFile("Sheep_video_annotations_datasets.zip", "1ec2048d4975f5d68e04c3229cb03d40", 157760285),),
            extract=("Sheep_video_annotations_datasets.zip",),
        ),
        Dataset(
            name="auth-sheep",
            record=17486513,
            doi="10.5281/zenodo.17486513",
            license="cc-by-4.0",
            title="AUTHSheep",
            files=(
                RemoteFile("ReadMe.txt", "d66e74f0c97c86502ad21aaa1aa1ef29", 750),
                RemoteFile("video1.mp4", "df80976b22d869394d823bbaf68d736b", 501744798),
                RemoteFile("video1_annotations_hbb.json", "37cbf28e82ba14d52d548e0ac4f0f742", 3958264),
                RemoteFile("video1_annotations_obb.json", "b9114cc1f436368f7a9c18039cc26247", 5828082),
                RemoteFile("video1_instances_default.json", "6569b46cc8e8e51ea3428c473400265b", 4923496),
                RemoteFile("video2.mp4", "81a856d8ad6ac526357459e29262cc80", 389283871),
                RemoteFile("video2_annotations_hbb.json", "0435a7e19b5f31f50d0495f974c0fe3c", 5691127),
                RemoteFile("video2_annotations_obb.json", "1ebe8ecd5e01e697e2fe00d14224c73e", 8374523),
                RemoteFile("video2_instances_default.json", "5f029188d1bf490c4b6c1e738dd5fd50", 7105238),
                RemoteFile("video3.mp4", "274b21033973e0b8ea81e8a473bd934d", 588343143),
                RemoteFile("video3_annotations_hbb.json", "fb441f00d81414eff58eb74ab8eee96e", 8528099),
                RemoteFile("video3_annotations_obb.json", "e732e8db1c6232839ed24f7944f4606a", 12603129),
                RemoteFile("video3_instances_default.json", "c7aabc43e1a0a040731e9452e9a6d768", 10650921),
                RemoteFile("video4.mp4", "b7765c5fe6e3c0d0c259caf2a5d294c3", 751196355),
                RemoteFile("video4_annotations_hbb.json", "7a032f179fedca47ec48bbde72e655e6", 9671247),
                RemoteFile("video4_annotations_obb.json", "e2c2e59ce228ec6fec053fdcf7802566", 14076940),
                RemoteFile("video4_instances_default.json", "12973f51f92b7dd3c146b96f98eb0e8a", 12162736),
            ),
        ),
        Dataset(
            name="icaerus-sheep-conditions",
            record=18889623,
            doi="10.5281/zenodo.18889623",
            license="cc-by-4.0",
            title="Drone images and their annotations of sheep in various conditions (for computer vision purpose)",
            files=(RemoteFile("dataset_11_images_avec_annotations.zip", "e4db4bf43c04754e3a1778421c1a06ce",
                              8432951071),),
            extract=("dataset_11_images_avec_annotations.zip",),
        ),
        Dataset(
            name="icaerus-goats",
            record=14929694,
            doi="10.5281/zenodo.14929694",
            license="cc-by-4.0",
            title="Drone images and their annotations of goats/small ruminants (for computer vision purpose)",
            files=(RemoteFile("Annotated_Goat_Dataset.zip", "fc74c9d9e4eeb54134876e3b04c86fa5", 176728327),),
            extract=("Annotated_Goat_Dataset.zip",),
        ),
    )
}


class FetchError(RuntimeError):
    """Набор нельзя получить или проверить."""


def _open(url: str, timeout: float = DEFAULT_TIMEOUT):
    if not url.startswith("https://zenodo.org/"):
        raise FetchError(f"неожиданный адрес: {url}")
    return urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=timeout)


def hash_file(path: Path) -> tuple[str, str]:
    """MD5 и SHA-256 файла (одним проходом)."""
    md5, sha = hashlib.md5(usedforsecurity=False), hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            md5.update(chunk)
            sha.update(chunk)
    return md5.hexdigest(), sha.hexdigest()


def fetch_record(ds: Dataset, timeout: float = DEFAULT_TIMEOUT) -> dict[str, str]:
    """Метаданные записи Zenodo → {имя файла: ссылка}. Сверяет DOI, лицензию и суммы."""
    with _open(API.format(record=ds.record), timeout) as resp:
        rec = json.load(resp)
    if rec.get("doi") != ds.doi:
        raise FetchError(f"{ds.name}: DOI записи {rec.get('doi')!r}, ожидался {ds.doi!r}")
    lic = (rec.get("metadata", {}).get("license") or {}).get("id")
    if lic != ds.license:
        raise FetchError(f"{ds.name}: лицензия записи {lic!r}, ожидалась {ds.license!r}")
    remote = {f["key"]: f for f in rec.get("files", [])}
    links = {}
    for rf in ds.files:
        meta = remote.get(rf.key)
        if meta is None:
            raise FetchError(f"{ds.name}: в записи нет файла {rf.key}")
        if meta.get("checksum") != f"md5:{rf.md5}":
            raise FetchError(f"{ds.name}/{rf.key}: сумма на Zenodo {meta.get('checksum')} не совпадает с зафиксированной")
        links[rf.key] = meta["links"]["self"]
    return links


def download(url: str, target: Path, timeout: float = DEFAULT_TIMEOUT) -> int:
    """Скачать в target через .part (атомарная замена). Возвращает число байт."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".part")
    total = 0
    try:
        with _open(url, timeout) as resp, open(tmp, "wb") as f:
            while chunk := resp.read(CHUNK):
                f.write(chunk)
                total += len(chunk)
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    return total


def safe_extract(archive: Path, dest: Path, nested: bool = True) -> int:
    """Распаковать zip, не выпуская файлы за пределы dest. Возвращает число файлов.

    Вложенные архивы (в наборе ICAERUS разметка MOT и YOLO по каждому видео
    лежит отдельными zip) распаковываются рядом, в каталог с тем же именем.
    """
    root = dest.resolve()
    n = 0
    inner: list[Path] = []
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            out = (root / info.filename).resolve()
            if out != root and root not in out.parents:
                raise FetchError(f"{archive.name}: путь вне каталога: {info.filename}")
            if info.is_dir():
                out.mkdir(parents=True, exist_ok=True)
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(out, "wb") as dst:
                while chunk := src.read(CHUNK):
                    dst.write(chunk)
            n += 1
            if nested and out.suffix.lower() == ".zip":
                inner.append(out)
    for path in inner:
        n += safe_extract(path, path.with_suffix(""), nested=False)
    return n


def verify(ds: Dataset, root: Path) -> dict[str, dict]:
    """Проверить файлы набора на диске. Возвращает {файл: {md5, sha256, size}}."""
    sums = {}
    for rf in ds.files:
        path = root / rf.key
        if not path.is_file():
            raise FetchError(f"{ds.name}: нет файла {path}")
        md5, sha = hash_file(path)
        if md5 != rf.md5:
            raise FetchError(f"{ds.name}/{rf.key}: MD5 {md5}, ожидался {rf.md5}")
        sums[rf.key] = {"md5": md5, "sha256": sha, "size": path.stat().st_size}
        logger.info("[%s] %s OK  md5=%s  sha256=%s", ds.name, rf.key, md5, sha)
    return sums


def fetch(ds: Dataset, out: Path, timeout: float = DEFAULT_TIMEOUT) -> dict[str, dict]:
    """Скачать недостающие файлы, проверить суммы, распаковать, записать SOURCE.json."""
    root = out / ds.name
    missing = [rf for rf in ds.files if not (root / rf.key).is_file() or hash_file(root / rf.key)[0] != rf.md5]
    if missing:
        links = fetch_record(ds, timeout)
        for rf in missing:
            logger.info("[%s] скачивание %s (%.1f МБ)", ds.name, rf.key, rf.size / 1e6)
            download(links[rf.key], root / rf.key, timeout)
    sums = verify(ds, root)
    for name in ds.extract:
        n = safe_extract(root / name, root)
        logger.info("[%s] распаковано %s: %d файлов", ds.name, name, n)
    source_path = root / "SOURCE.json"
    # Дата скачивания меняется, только если что-то действительно скачано
    downloaded = None
    if not missing and source_path.is_file():
        downloaded = json.loads(source_path.read_text(encoding="utf-8")).get("downloaded")
    source = {
        "dataset": ds.name,
        "title": ds.title,
        "doi": ds.doi,
        "url": f"https://doi.org/{ds.doi}",
        "license": ds.license,
        "downloaded": downloaded or dt.datetime.now(dt.UTC).astimezone().date().isoformat(),  # местная дата
        "files": sums,
    }
    source_path.write_text(json.dumps(source, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return sums


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Скачать и проверить открытые наборы данных (Zenodo).")
    p.add_argument("--dataset", choices=sorted(DATASETS), action="append",
                   help="Какой набор (можно несколько раз; по умолчанию — все).")
    p.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Каталог наборов (по умолчанию data/external).")
    p.add_argument("--verify-only", action="store_true", help="Только проверить суммы уже скачанных файлов.")
    p.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    p.add_argument("--verbose", "-v", action="store_true")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")

    failed = 0
    for name in args.dataset or sorted(DATASETS):
        ds = DATASETS[name]
        try:
            if args.verify_only:
                verify(ds, args.out / ds.name)
            else:
                fetch(ds, args.out, args.timeout)
        except (FetchError, OSError, zipfile.BadZipFile) as exc:
            logger.error("%s", exc)
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
