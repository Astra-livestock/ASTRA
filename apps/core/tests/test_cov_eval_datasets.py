"""scripts/fetch_eval_datasets.py — открытые наборы данных для оценки (docs/DATASETS.md).

Сеть не используется: ответы Zenodo подменяются, наборы — крошечные поддельные.
"""
import hashlib
import importlib.util
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest
from django.conf import settings

ROOT = Path(settings.BASE_DIR)
_spec = importlib.util.spec_from_file_location("fetch_eval_datasets", ROOT / "scripts" / "fetch_eval_datasets.py")
fed = importlib.util.module_from_spec(_spec)
# dataclasses ищут модуль в sys.modules
sys.modules.setdefault("fetch_eval_datasets", fed)
_spec.loader.exec_module(fed)


def _zip_bytes(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _md5(data):
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def fake(monkeypatch):
    """Поддельный набор: архив + текстовый файл и ответы Zenodo для него."""
    inner = _zip_bytes({"gt/gt.txt": b"1,1,0,0,5,5\n"})
    archive = _zip_bytes({"Sheep/Videos/a.txt": b"frame", "Sheep/MOT1.1/MOT_v1.zip": inner})
    readme = b"readme"
    ds = fed.Dataset(
        name="fake", record=1, doi="10.5281/zenodo.1", license="cc-by-4.0", title="Fake",
        files=(fed.RemoteFile("data.zip", _md5(archive), len(archive)), fed.RemoteFile("ReadMe.txt", _md5(readme), 6)),
        extract=("data.zip",),
    )
    record = {
        "doi": ds.doi,
        "metadata": {"license": {"id": "cc-by-4.0"}},
        "files": [
            {"key": "data.zip", "checksum": f"md5:{_md5(archive)}",
             "links": {"self": "https://zenodo.org/api/records/1/files/data.zip/content"}},
            {"key": "ReadMe.txt", "checksum": f"md5:{_md5(readme)}",
             "links": {"self": "https://zenodo.org/api/records/1/files/ReadMe.txt/content"}},
        ],
    }
    calls = []

    def fake_open(url, timeout=None):
        calls.append(url)
        if url == "https://zenodo.org/api/records/1":
            return _Resp(json.dumps(record).encode())
        if url.endswith("data.zip/content"):
            return _Resp(archive)
        if url.endswith("ReadMe.txt/content"):
            return _Resp(readme)
        raise AssertionError(url)

    monkeypatch.setattr(fed, "_open", fake_open)
    monkeypatch.setitem(fed.DATASETS, "fake", ds)
    return ds, record, calls


def test_registry_pins_both_datasets():
    gate = fed.DATASETS["icaerus-sheep-gate"]
    assert gate.doi == "10.5281/zenodo.12094356"
    assert gate.files[0].md5 == "1ec2048d4975f5d68e04c3229cb03d40"
    auth = fed.DATASETS["auth-sheep"]
    assert auth.doi == "10.5281/zenodo.17486513"
    assert {f.key for f in auth.files} >= {"video1.mp4", "video4_annotations_hbb.json", "ReadMe.txt"}
    assert all(d.license == "cc-by-4.0" for d in fed.DATASETS.values())


def test_fetch_downloads_verifies_and_extracts(fake, tmp_path):
    ds, _, calls = fake
    assert fed.main(["--dataset", "fake", "--out", str(tmp_path)]) == 0
    root = tmp_path / "fake"
    # вложенный архив распакован рядом, в каталог с тем же именем
    assert (root / "Sheep" / "MOT1.1" / "MOT_v1" / "gt" / "gt.txt").read_bytes() == b"1,1,0,0,5,5\n"
    source = json.loads((root / "SOURCE.json").read_text(encoding="utf-8"))
    assert source["doi"] == ds.doi and source["license"] == "cc-by-4.0"
    assert source["files"]["ReadMe.txt"]["sha256"] == hashlib.sha256(b"readme").hexdigest()
    assert not list(root.glob("*.part"))
    # Повторный запуск: файлы целы — сеть не нужна, дата скачивания прежняя
    source["downloaded"] = "2000-01-01"
    (root / "SOURCE.json").write_text(json.dumps(source), encoding="utf-8")
    calls.clear()
    assert fed.main(["--dataset", "fake", "--out", str(tmp_path)]) == 0
    assert calls == []
    assert json.loads((root / "SOURCE.json").read_text(encoding="utf-8"))["downloaded"] == "2000-01-01"


def test_verify_only_reports_missing_and_corrupt(fake, tmp_path):
    assert fed.main(["--dataset", "fake", "--out", str(tmp_path), "--verify-only"]) == 1
    assert fed.main(["--dataset", "fake", "--out", str(tmp_path)]) == 0
    assert fed.main(["--dataset", "fake", "--out", str(tmp_path), "--verify-only"]) == 0
    (tmp_path / "fake" / "ReadMe.txt").write_bytes(b"tampered")
    assert fed.main(["--dataset", "fake", "--out", str(tmp_path), "--verify-only"]) == 1


@pytest.mark.parametrize("patch, message", [
    (lambda r: r.update(doi="10.5281/zenodo.2"), "DOI"),
    (lambda r: r["metadata"].update(license={"id": "cc-by-nc-4.0"}), "лицензия"),
    (lambda r: r["files"].pop(), "нет файла"),
    (lambda r: r["files"][0].update(checksum="md5:" + "0" * 32), "сумма"),
])
def test_record_mismatch_is_refused(fake, patch, message):
    ds, record, _ = fake
    patch(record)
    with pytest.raises(fed.FetchError, match=message):
        fed.fetch_record(ds)


def test_corrupt_download_fails(fake, monkeypatch, tmp_path):
    ds, _, _ = fake
    orig = fed._open

    def corrupt(url, timeout=None):
        return _Resp(b"junk") if url.endswith("ReadMe.txt/content") else orig(url, timeout)

    monkeypatch.setattr(fed, "_open", corrupt)
    assert fed.main(["--dataset", "fake", "--out", str(tmp_path)]) == 1


def test_safe_extract_rejects_path_traversal(tmp_path):
    archive = tmp_path / "evil.zip"
    archive.write_bytes(_zip_bytes({"../escape.txt": b"x"}))
    with pytest.raises(fed.FetchError, match="вне каталога"):
        fed.safe_extract(archive, tmp_path / "dest")
    assert not (tmp_path / "escape.txt").exists()


def test_open_refuses_foreign_host():
    with pytest.raises(fed.FetchError, match="неожиданный адрес"):
        fed._open("https://example.com/file")
