"""Отставание закреплённых версий от последних патч-выпусков.

Проверяет:

* Django из requirements.txt — есть ли на PyPI более новый выпуск той же
  ветки (например, 5.2.19 при закреплённой 5.2.18);
* образы ``тег@sha256:digest`` в docker-compose*.yml, Dockerfile и
  nginx/Dockerfile — совпадает
  ли закреплённый digest с текущим digest тега в Docker Hub. Другой digest
  значит, что под тем же тегом вышла новая сборка (патч-выпуск PostgreSQL,
  nginx, Redis, Python или исправления базовой ОС).

Код возврата 1, если что-то отстаёт; обновление — scripts/lock-requirements.sh
и scripts/update-image-pins.sh (docs/RUNBOOK.md, раздел 9). Запускается
еженедельно в .github/workflows/security-weekly.yml.

    python scripts/check_release_lag.py

Reports pinned Django and Docker images that lag behind the latest patch
release. Exit code 1 if anything lags.
"""
from __future__ import annotations

import json
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IMAGE_FILES = ("docker-compose.yml", "docker-compose.dev.yml", "Dockerfile", "nginx/Dockerfile")
PINNED_IMAGE = re.compile(r"(?<![\w./])([a-z0-9][a-z0-9./-]*):([0-9][a-z0-9.-]*)@(sha256:[0-9a-f]{64})")
INDEX_TYPES = ", ".join((
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
))
TIMEOUT = 30


def _open(url: str, headers: dict | None = None, method: str = "GET"):
    req = urllib.request.Request(url, headers=headers or {}, method=method)
    return urllib.request.urlopen(req, timeout=TIMEOUT)  # noqa: S310 - только https-адреса ниже


def _version(text: str) -> tuple[int, ...] | None:
    return tuple(int(p) for p in text.split(".")) if re.fullmatch(r"\d+(\.\d+)*", text) else None


def latest_patch(package: str, pinned: str) -> str:
    """Последний выпуск PyPI той же ветки major.minor, что и pinned (без пред-выпусков)."""
    with _open(f"https://pypi.org/pypi/{package}/json") as resp:
        releases = json.load(resp)["releases"]
    branch = _version(pinned)[:2]
    same = [v for v in (_version(r) for r, files in releases.items() if files) if v and v[:2] == branch]
    return ".".join(map(str, max(same, default=_version(pinned))))


def django_lag(requirements: Path) -> list[str]:
    pinned = re.search(r"^django==([\d.]+)\s*$", requirements.read_text(encoding="utf-8"), re.M | re.I).group(1)
    latest = latest_patch("Django", pinned)
    if _version(latest) > _version(pinned):
        return [f"Django {pinned} -> {latest} (requirements.txt, scripts/lock-requirements.sh)"]
    return []


def current_digest(repo: str, tag: str) -> str:
    """Digest тега в Docker Hub (индекс образа — то же, что пишет update-image-pins.sh)."""
    name = repo if "/" in repo else f"library/{repo}"
    token_url = f"https://auth.docker.io/token?service=registry.docker.io&scope=repository:{name}:pull"
    with _open(token_url) as resp:
        token = json.load(resp)["token"]
    headers = {"Authorization": f"Bearer {token}", "Accept": INDEX_TYPES}
    with _open(f"https://registry-1.docker.io/v2/{name}/manifests/{tag}", headers, method="HEAD") as resp:
        return resp.headers["Docker-Content-Digest"]


def image_lag(root: Path) -> list[str]:
    pinned: dict[tuple[str, str], str] = {}
    for f in IMAGE_FILES:
        path = root / f
        if path.exists():
            for repo, tag, digest in PINNED_IMAGE.findall(path.read_text(encoding="utf-8")):
                pinned[(repo, tag)] = digest
    lag = []
    for (repo, tag), digest in sorted(pinned.items()):
        latest = current_digest(repo, tag)
        if latest != digest:
            lag.append(f"{repo}:{tag} {digest[:19]}… -> {latest[:19]}… (scripts/update-image-pins.sh)")
    return lag


def main(root: Path = ROOT) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    lag = django_lag(root / "requirements.txt") + image_lag(root)
    for line in lag:
        print("Отстаёт / lags:", line)
    if not lag:
        print("Закреплённые версии актуальны / pinned versions are up to date")
    return 1 if lag else 0


if __name__ == "__main__":
    sys.exit(main())
