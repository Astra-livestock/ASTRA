"""scripts/deploy.sh: приёмка версии и откат (T-22, F-021 аудита).

git, docker и gh подменяются заглушками: проверяется логика скрипта —
успех, отказ приёмки, ошибка docker compose up, ошибка сборки, точное
имя зашифрованной страховочной копии.
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from django.conf import settings

BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(not BASH, reason="нужен bash")

STUBS = {
    "git": r"""#!/bin/bash
echo "git $*" >> "$LOG"
case "$*" in
  "rev-parse HEAD") echo prevcommit ;;
  "rev-parse --short HEAD") echo newver1 ;;
  rev-parse*) echo newcommit ;;
esac
""",
    "gh": r"""#!/bin/bash
case "$*" in run*) echo "completed success" ;; esac
""",
    "docker": r"""#!/bin/bash
echo "docker $*" >> "$LOG"
case "$*" in
  "compose ps --status running --services") echo web ;;
  *backup_now*) echo "База: ok"; echo "BACKUP_PATH=/backups/farmdb_20261118_120000.dump.enc" ;;
  "compose build"*) exit "${FAIL_BUILD:-0}" ;;
  "compose up"*)
    echo "$APP_VERSION" > "$STATE_DIR/running"
    [ "$APP_VERSION" = "${FAIL_UP_FOR:-none}" ] && exit 1 ; exit 0 ;;
  "compose ps -q web") echo cid ;;
  inspect*) echo healthy ;;
  *release_check*) [ "$(cat "$STATE_DIR/running")" = "${BAD_VERSION:-none}" ] && exit 1 ; exit 0 ;;
esac
exit 0
""",
}


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(Path(settings.BASE_DIR) / "scripts" / "deploy.sh", root / "scripts" / "deploy.sh")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in STUBS.items():
        p = bin_dir / name
        p.write_text(body, encoding="utf-8", newline="\n")
        p.chmod(0o755)
    return root, bin_dir, tmp_path


def run(repo, **env):
    root, bin_dir, tmp = repo
    full = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "LOG": str(tmp / "calls.log"),
            "STATE_DIR": str(tmp), "DEPLOY_WAIT_TRIES": "2", "DEPLOY_WAIT_SEC": "0", **env}
    proc = subprocess.run([BASH, "scripts/deploy.sh"], cwd=root, env=full, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=120)
    calls = (tmp / "calls.log").read_text(encoding="utf-8") if (tmp / "calls.log").exists() else ""
    return proc, calls


def test_success_marks_version(repo):
    proc, calls = run(repo)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (repo[0] / ".deploy-state").read_text().strip() == "newver1"
    assert "release_check" in calls


def test_failed_acceptance_rolls_back_with_exact_backup_name(repo):
    proc, calls = run(repo, BAD_VERSION="newver1")
    assert proc.returncode == 1
    assert not (repo[0] / ".deploy-state").exists()
    assert "restore.sh /backups/farmdb_20261118_120000.dump.enc" in proc.stdout
    assert "git checkout --quiet --detach prevcommit" in calls
    assert "Прежняя версия latest работает" in proc.stdout


def test_compose_up_error_rolls_back(repo):
    proc, calls = run(repo, FAIL_UP_FOR="newver1")
    assert proc.returncode == 1
    assert "docker compose up завершился ошибкой" in proc.stdout
    assert calls.count("compose up") == 2  # новая версия и откат


def test_build_error_keeps_running_version(repo):
    proc, calls = run(repo, FAIL_BUILD="1")
    assert proc.returncode == 1
    assert "compose up" not in calls
    assert "git checkout --quiet --detach prevcommit" in calls


def test_rollback_reports_failed_previous_version(repo):
    proc, _ = run(repo, BAD_VERSION="latest", FAIL_UP_FOR="newver1")
    assert proc.returncode == 1
    assert "прежняя версия не прошла приёмку" in proc.stdout
