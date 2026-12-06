"""Tests for scripts/backup.sh and scripts/restore.sh (POSIX-sh data/ tar helpers).

Guards:
- scripts exist and are executable/readable
- POSIX shebang + no bashisms
- /bin/sh -n syntax check under dash
- backup/restore roundtrip is byte-identical
- restore refuses non-empty target without --force
- backup fails clearly when data/ is missing
- docs cross-link the scripts (no doc drift)

Does not touch Makefile, postgres/S3 paths, or existing runbook content.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKUP_SH = REPO_ROOT / "scripts" / "backup.sh"
RESTORE_SH = REPO_ROOT / "scripts" / "restore.sh"


def _run(cmd, *, env=None, cwd=None, check=False):
    merged = os.environ.copy()
    if env:
        merged.update(env)
    return subprocess.run(
        cmd,
        env=merged,
        cwd=cwd or str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=check,
    )


def test_scripts_exist_and_executable():
    for script in (BACKUP_SH, RESTORE_SH):
        assert script.is_file(), f"{script} missing"
        assert script.stat().st_size > 0, f"{script} empty"
        # Recommended convention (match generate-sbom.sh): executable bit.
        assert os.access(script, os.X_OK), f"{script} not executable"
        assert os.access(script, os.R_OK), f"{script} not readable"


def test_posix_sh_shebang_and_no_bashisms():
    forbidden = (
        "pipefail",
        "[[",
        "]]",
        "declare -A",
        "$'",
        "source ",
    )
    for script in (BACKUP_SH, RESTORE_SH):
        text = script.read_text(encoding="utf-8")
        first = text.splitlines()[0].strip()
        assert first in ("#!/bin/sh", "#!/usr/bin/env sh"), (
            f"{script.name} shebang must be POSIX sh, got: {first!r}"
        )
        assert "set -eu" in text, f"{script.name} must set -eu"
        assert "-o pipefail" not in text, f"{script.name} must not use pipefail"
        for token in forbidden:
            assert token not in text, f"{script.name} contains bashism {token!r}"


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="/bin/sh missing")
def test_sh_n_syntax_under_bin_sh():
    for script in (BACKUP_SH, RESTORE_SH):
        proc = subprocess.run(
            ["/bin/sh", "-n", str(script)],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, (
            f"{script.name} failed /bin/sh -n:\n{proc.stderr}"
        )


def _make_fake_data(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    (data / "objects" / "validated").mkdir(parents=True)
    (data / "opendoc.db").write_bytes(b"sqlite-fixture-bytes\x00\x01")
    (data / "objects" / "validated" / "x.pdf").write_bytes(b"%PDF-1.4 fixture")
    return data


def test_backup_restore_roundtrip(tmp_path: Path):
    data = _make_fake_data(tmp_path)
    dest = tmp_path / "backups"
    restore_dir = tmp_path / "restore"
    restore_dir.mkdir()

    env = {
        "DATA_DIR": str(data),
        "OPENDOC_QUIESCE": "0",
    }
    proc = _run([str(BACKUP_SH), str(dest)], env=env)
    assert proc.returncode == 0, f"backup failed:\n{proc.stderr}\n{proc.stdout}"

    archives = list(dest.glob("*.tar.gz"))
    assert len(archives) == 1, f"expected one archive, got {archives}"
    archive = archives[0]
    assert archive.stat().st_size > 0

    listing = subprocess.run(
        ["tar", "-tzf", str(archive)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "opendoc.db" in listing
    assert "objects/" in listing or "objects" in listing

    proc = _run([str(RESTORE_SH), str(archive), str(restore_dir)], env=env)
    assert proc.returncode == 0, f"restore failed:\n{proc.stderr}\n{proc.stdout}"

    assert (restore_dir / "opendoc.db").read_bytes() == (
        data / "opendoc.db"
    ).read_bytes()
    assert (restore_dir / "objects" / "validated" / "x.pdf").read_bytes() == (
        data / "objects" / "validated" / "x.pdf"
    ).read_bytes()


def test_restore_refuses_nonempty_target_without_force(tmp_path: Path):
    data = _make_fake_data(tmp_path)
    dest = tmp_path / "backups"
    env = {"DATA_DIR": str(data), "OPENDOC_QUIESCE": "0"}
    proc = _run([str(BACKUP_SH), str(dest)], env=env)
    assert proc.returncode == 0, proc.stderr
    archive = next(dest.glob("*.tar.gz"))

    target = tmp_path / "nonempty"
    target.mkdir()
    marker = target / "marker.txt"
    marker.write_text("keep-me", encoding="utf-8")

    proc = _run([str(RESTORE_SH), str(archive), str(target)], env=env)
    assert proc.returncode != 0, "restore must refuse non-empty target"
    assert "not empty" in (proc.stderr + proc.stdout).lower()
    assert marker.read_text(encoding="utf-8") == "keep-me", "marker must not be clobbered"

    # --force path succeeds and overwrites.
    proc = _run(
        [str(RESTORE_SH), str(archive), str(target), "--force"], env=env
    )
    assert proc.returncode == 0, f"--force restore failed:\n{proc.stderr}"
    assert (target / "opendoc.db").read_bytes() == (data / "opendoc.db").read_bytes()


def test_backup_fails_clearly_when_data_missing(tmp_path: Path):
    missing = tmp_path / "no-such-data"
    dest = tmp_path / "backups"
    env = {"DATA_DIR": str(missing), "OPENDOC_QUIESCE": "0"}
    proc = _run([str(BACKUP_SH), str(dest)], env=env)
    assert proc.returncode != 0
    combined = (proc.stderr + proc.stdout).lower()
    assert "data" in combined, "stderr/stdout must mention data/"
    assert "not found" in combined or "missing" in combined


def test_docs_crosslink_scripts():
    runbook_backup = (REPO_ROOT / "docs" / "operations" / "runbook-backup.md").read_text(
        encoding="utf-8"
    )
    runbook_restore = (REPO_ROOT / "docs" / "operations" / "runbook-restore.md").read_text(
        encoding="utf-8"
    )
    drill = (REPO_ROOT / "docs" / "operations" / "restore-drill-checklist.md").read_text(
        encoding="utf-8"
    )
    guide = (REPO_ROOT / "docs" / "guides" / "backup-restore.md").read_text(
        encoding="utf-8"
    )

    assert "scripts/backup.sh" in runbook_backup
    assert "scripts/restore.sh" in runbook_restore
    assert "scripts/backup.sh" in drill and "scripts/restore.sh" in drill
    assert "scripts/backup.sh" in guide
    assert "scripts/restore.sh" in guide
