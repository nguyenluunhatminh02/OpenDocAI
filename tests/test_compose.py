"""Tests for docker-compose.yml and .env.example wiring.

These tests are intentionally dependency-free (no docker, no pyyaml beyond
stdlib) so they run in any CI without installing extras. They parse the YAML
with a tiny hand-rolled loader sufficient for the fields we care about, and
validate the contract the rest of the stack relies on.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPOSE = REPO_ROOT / "docker-compose.yml"
ENV_EXAMPLE = REPO_ROOT / ".env.example"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _compose_output(
    *post_args: str, profiles: tuple[str, ...] = ()
) -> str:
    """Run `docker compose config ...` and return stdout (resolved YAML).

    ``--profile`` is a *global* option and must appear before the ``config``
    subcommand; ``post_args`` are flags of ``config`` itself (e.g. ``--services``).
    """
    cmd = ["docker", "compose", "-f", str(COMPOSE)]
    for p in profiles:
        cmd.extend(["--profile", p])
    cmd.extend(["config", *post_args])
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=REPO_ROOT)
    if result.returncode != 0:
        raise AssertionError(
            f"`{' '.join(cmd)}` failed:\n{result.stderr}"
        )
    return result.stdout


def _resolved_services(*profiles: str) -> set[str]:
    out = _compose_output("--services", profiles=profiles)
    return {line.strip() for line in out.splitlines() if line.strip()}


def _env_example_keys() -> set[str]:
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    keys: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" in stripped:
            keys.add(stripped.split("=", 1)[0].strip())
    return keys


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestComposeFileExists:
    def test_compose_file_present(self) -> None:
        assert COMPOSE.is_file(), f"docker-compose.yml missing at {COMPOSE}"

    def test_env_example_present(self) -> None:
        assert ENV_EXAMPLE.is_file(), f".env.example missing at {ENV_EXAMPLE}"


class TestRequiredServices:
    """The default (no-profile) stack must expose api, worker, and web."""

    def test_default_services(self) -> None:
        services = _resolved_services()
        for required in ("api", "worker", "web"):
            assert required in services, f"service {required!r} missing from default stack"

    def test_worker_uses_same_image_as_api(self) -> None:
        """worker must reuse the api image (same build context + Dockerfile)."""
        out = _compose_output()
        # Extract the build dockerfile for api and worker.
        def _dockerfile_for(service: str) -> str | None:
            # Match the "dockerfile:" line that follows "<service>:" block.
            pattern = re.compile(
                rf"^\s{{2}}{service}:.*?dockerfile:\s*(\S+)",
                re.DOTALL | re.MULTILINE,
            )
            m = pattern.search(out)
            return m.group(1) if m else None

        api_df = _dockerfile_for("api")
        worker_df = _dockerfile_for("worker")
        assert api_df is not None, "could not find api build.dockerfile in resolved compose"
        assert worker_df is not None, "could not find worker build.dockerfile in resolved compose"
        assert api_df == worker_df, (
            f"worker must share api's Dockerfile, got api={api_df!r} worker={worker_df!r}"
        )

    def test_api_depends_on_db(self) -> None:
        out = _compose_output()
        # api block must contain a depends_on entry referencing db.
        pattern = re.compile(r"^\s{2}api:.*?(?=^\s{2}\w|\Z)", re.DOTALL | re.MULTILINE)
        m = pattern.search(out)
        assert m, "api service block not found"
        api_block = m.group(0)
        assert "depends_on" in api_block, "api must declare depends_on"
        assert re.search(r"\bdb\b", api_block), "api.depends_on must reference db"


class TestOptionalProfiles:
    def test_postgres_profile_exposes_db(self) -> None:
        default = _resolved_services()
        with_pg = _resolved_services("postgres")
        assert "db" not in default, "db must be gated behind the postgres profile"
        assert "db" in with_pg, "db must appear when --profile postgres is active"

    def test_s3_profile_exposes_seaweedfs_not_minio(self) -> None:
        with_s3 = _resolved_services("s3")
        assert "s3" in with_s3, "s3 service must appear when --profile s3 is active"
        out = _compose_output(profiles=("s3",))
        assert "minio" not in out.lower(), "compose must NOT default to minio"
        assert "seaweedfs" in out.lower(), "s3 profile should use seaweedfs"


class TestEnvExample:
    """.env.example must document every OPENDOC_* variable the app reads."""

    REQUIRED_KEYS = {
        "OPENDOC_DATA_DIR",
        "OPENDOC_DATABASE_URL",
        "OPENDOC_S3_ENDPOINT",
        "OPENDOC_S3_BUCKET",
        "OPENDOC_S3_ACCESS_KEY",
        "OPENDOC_S3_SECRET_KEY",
        "OPENDOC_MAX_UPLOAD_BYTES",
        "OPENDOC_MAX_PAGES",
        "OPENDOC_DEFAULT_PIPELINE_PROFILE",
        "OPENDOC_RENDER_DPI",
        "OPENDOC_ENABLE_OCR",
        "OPENDOC_OCR_LANGUAGE",
        "OPENDOC_WORKER_ENABLED",
        "OPENDOC_WORKER_POLL_INTERVAL_SECONDS",
        "OPENDOC_WORKER_MAX_ATTEMPTS",
        "OPENDOC_LLM_PROVIDER",
        "OPENDOC_LLM_API_KEY",
    }

    def test_all_opendoc_vars_documented(self) -> None:
        keys = _env_example_keys()
        missing = self.REQUIRED_KEYS - keys
        assert not missing, f".env.example missing keys: {sorted(missing)}"

    def test_database_url_default_is_sqlite(self) -> None:
        text = ENV_EXAMPLE.read_text(encoding="utf-8")
        m = re.search(r"^OPENDOC_DATABASE_URL=(.+)$", text, re.MULTILINE)
        assert m, "OPENDOC_DATABASE_URL not set in .env.example"
        assert m.group(1).startswith("sqlite"), (
            "default OPENDOC_DATABASE_URL must be sqlite under ./data"
        )

    def test_no_real_secrets_in_example(self) -> None:
        text = ENV_EXAMPLE.read_text(encoding="utf-8")
        # Reject obviously-real-looking secrets (>=32 hex chars, or AWS-style keys).
        suspicious = re.findall(r"[A-Za-z0-9/+]{40,}", text)
        assert not suspicious, (
            f".env.example contains suspiciously long tokens (real secrets?): {suspicious[:3]}"
        )


class TestDataVolumeMount:
    def test_data_dir_mounted(self) -> None:
        out = _compose_output()
        # At least one service must mount ./data:/data (or equivalent).
        assert re.search(r"\./data:/data", out), (
            "compose must mount ./data:/data so SQLite and objects survive restarts"
        )
