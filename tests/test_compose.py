"""Tests for docker-compose.yml and .env.example wiring.

These tests are intentionally dependency-free (no docker, no pyyaml beyond
stdlib) so they run in any CI without installing extras. They parse the YAML
with a tiny hand-rolled loader sufficient for the fields we care about, and
validate the contract the rest of the stack relies on.
"""

from __future__ import annotations

import os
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


def _compose_run_clean(
    *post_args: str,
    profiles: tuple[str, ...] = (),
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run `docker compose config` without leaking host/CI env vars (e.g. a
    stray POSTGRES_PASSWORD), so interpolation tests control the exact inputs.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("POSTGRES_")}
    env.update(extra_env or {})
    cmd = ["docker", "compose", "-f", str(COMPOSE)]
    for p in profiles:
        cmd.extend(["--profile", p])
    cmd.extend(["config", *post_args])
    return subprocess.run(
        cmd, capture_output=True, text=True, cwd=REPO_ROOT, env=env
    )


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


class TestPostgresPasswordFailFast:
    """The postgres profile must refuse to start with default/empty credentials
    (Master Plan §17.6)."""

    def test_no_default_changeme_interpolation(self) -> None:
        text = COMPOSE.read_text(encoding="utf-8")
        assert "changeme}" not in text, (
            "compose must not fall back to the 'changeme' default password"
        )

    def test_password_interpolation_has_no_default(self) -> None:
        """POSTGRES_PASSWORD must interpolate to empty when unset (so the
        default no-profile stack still resolves) — the fail-fast lives in the
        entrypoint, which rejects empty/changeme at container start."""
        text = COMPOSE.read_text(encoding="utf-8")
        m = re.search(r"POSTGRES_PASSWORD:\s*(\$\{[^}]+\})", text)
        assert m, "POSTGRES_PASSWORD interpolation not found"
        assert m.group(1) == "${POSTGRES_PASSWORD:-}", (
            f"expected ${{POSTGRES_PASSWORD:-}}, got {m.group(1)}"
        )

    def test_entrypoint_rejects_empty_and_changeme(self) -> None:
        text = COMPOSE.read_text(encoding="utf-8")
        assert "docker-entrypoint.sh" in text, (
            "db must hand off to the postgres image entrypoint after validating"
        )
        assert '"$$POSTGRES_PASSWORD" = "changeme"' in text, (
            "db entrypoint must reject the literal 'changeme' password"
        )
        assert '-z "$$POSTGRES_PASSWORD"' in text, (
            "db entrypoint must reject an empty password"
        )

    def test_entrypoint_script_fails_fast(self, tmp_path: Path) -> None:
        """Execute the embedded entrypoint guard with stub env vars."""
        text = COMPOSE.read_text(encoding="utf-8")
        # Extract the shell body between the -c flag and its closing quote.
        m = re.search(
            r'entrypoint:\s*\n\s*-\s*/bin/sh\s*\n\s*-\s*-c\s*\n\s*-\s*\|\n(.*?)\n\s*exec docker-entrypoint\.sh',
            text,
            re.DOTALL,
        )
        assert m, "could not extract db entrypoint script from compose"
        script = m.group(1)
        # Un-escape compose $$ -> $ so the script runs as plain shell.
        script = script.replace("$$", "$")

        stub_dir = tmp_path / "bin"
        stub_dir.mkdir()
        stub = stub_dir / "docker-entrypoint.sh"
        stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        stub.chmod(0o755)

        def _run(password: str | None) -> subprocess.CompletedProcess[str]:
            env = {"PATH": f"{stub_dir}:{os.environ['PATH']}"}
            if password is not None:
                env["POSTGRES_PASSWORD"] = password
            else:
                env.pop("POSTGRES_PASSWORD", None)
            return subprocess.run(
                ["sh", "-c", script, "postgres"],
                capture_output=True,
                text=True,
                env=env,
            )

        for bad in (None, "", "changeme"):
            result = _run(bad)
            assert result.returncode != 0, (
                f"entrypoint must fail fast for password={bad!r}, "
                f"got rc={result.returncode}"
            )
            assert "POSTGRES_PASSWORD" in (result.stderr + result.stdout)

        ok = _run("s3cure-not-default")
        assert ok.returncode == 0, (
            f"entrypoint must accept a strong password: {ok.stderr}"
        )

    def test_config_ok_without_password_for_default_stack(self) -> None:
        """The default (no-profile) stack must still resolve without
        POSTGRES_PASSWORD — fail-fast only applies when db actually starts."""
        result = _compose_run_clean("--services")
        assert result.returncode == 0, (
            f"default stack must resolve without POSTGRES_PASSWORD: {result.stderr}"
        )
        services = set(result.stdout.split())
        assert {"api", "worker", "web"} <= services

    def test_config_ok_with_strong_password(self) -> None:
        result = _compose_run_clean(
            "--services",
            profiles=("postgres",),
            extra_env={"POSTGRES_PASSWORD": "s3cure-not-default"},
        )
        assert result.returncode == 0, (
            f"compose config must succeed with a real password: {result.stderr}"
        )
        assert "db" in result.stdout.split()

    def test_env_example_has_no_default_password(self) -> None:
        text = ENV_EXAMPLE.read_text(encoding="utf-8")
        m = re.search(r"^POSTGRES_PASSWORD=(.*)$", text, re.MULTILINE)
        assert m, "POSTGRES_PASSWORD missing from .env.example"
        assert m.group(1).strip() in ("", "changeme"), (
            ".env.example must not ship a usable default POSTGRES_PASSWORD"
        )
        assert m.group(1).strip() != "changeme", (
            ".env.example must not suggest 'changeme' as the password value"
        )


class TestWorkerIsolationAndLimits:
    """Master Plan SS17.3: worker runs read-only with CPU/memory/PID limits."""

    def test_worker_read_only_rootfs(self) -> None:
        out = _compose_output()
        block = re.search(
            r"^  worker:.*?(?=^\S|\Z)", out, re.DOTALL | re.MULTILINE
        )
        assert block, "worker service block not found in resolved compose"
        assert re.search(r"read_only:\s*true", block.group(0)), (
            "worker must set read_only: true"
        )

    def test_worker_resource_limits(self) -> None:
        out = _compose_output()
        block = re.search(
            r"^  worker:.*?(?=^\S|\Z)", out, re.DOTALL | re.MULTILINE
        )
        assert block, "worker service block not found in resolved compose"
        body = block.group(0)
        assert re.search(r"(?m)^\s+mem_limit:\s*\S+", body), "worker must set mem_limit"
        assert re.search(r"(?m)^\s+cpus:\s*['\"]?\d", body), "worker must set cpus"
        assert re.search(r"(?m)^\s+pids_limit:\s*\d+", body), "worker must set pids_limit"

    def test_worker_tmpfs_for_scratch_space(self) -> None:
        out = _compose_output()
        block = re.search(
            r"^  worker:.*?(?=^\S|\Z)", out, re.DOTALL | re.MULTILINE
        )
        assert block, "worker service block not found in resolved compose"
        assert "/tmp" in block.group(0), (
            "read-only worker rootfs needs a /tmp tmpfs for scratch files"
        )

    def test_worker_image_runs_non_root(self) -> None:
        worker_df = REPO_ROOT / "infra" / "docker" / "Dockerfile.worker"
        text = worker_df.read_text(encoding="utf-8")
        users = re.findall(r"(?im)^USER\s+(\S+)", text)
        assert users, "Dockerfile.worker must set USER"
        assert users[-1].lower() not in {"root", "0"}, (
            f"worker image must run non-root, got USER {users[-1]!r}"
        )


class TestLoopbackPortBindings:
    """Backing services (postgres, s3) must not be reachable off-host."""

    def test_postgres_and_s3_bind_loopback(self) -> None:
        result = _compose_run_clean(
            profiles=("postgres", "s3"),
            extra_env={"POSTGRES_PASSWORD": "s3cure-not-default"},
        )
        assert result.returncode == 0, result.stderr
        resolved = result.stdout
        # Compose v2 long-format ports: host_ip: "127.0.0.1"
        host_ips = re.findall(r"host_ip:\s*['\"]?([^'\"\s]+)", resolved)
        # Short-format fallback: 127.0.0.1:5432:5432
        short = re.findall(r"-\s*['\"]?(\d+\.\d+\.\d+\.\d+):\d+:\d+", resolved)
        all_ips = host_ips + short
        assert all_ips, (
            "no host_ip/port bindings found — cannot verify loopback binding"
        )
        for ip in all_ips:
            assert ip.startswith("127.0.0.1"), (
                f"postgres/s3 must bind to 127.0.0.1, got {ip!r}"
            )

    def test_raw_compose_pins_backing_service_bindings(self) -> None:
        text = COMPOSE.read_text(encoding="utf-8")
        assert re.search(r'"127\.0\.0\.1:\$\{POSTGRES_PORT', text), (
            "db ports must pin the host side to 127.0.0.1"
        )
        assert re.search(r'"127\.0\.0\.1:\$\{SEAWEEDFS_S3_PORT', text), (
            "s3 ports must pin the host side to 127.0.0.1"
        )


class TestHealthchecks:
    """Every service in the default stack must declare a healthcheck."""

    def test_default_services_have_healthchecks(self) -> None:
        out = _compose_output()
        for service in ("api", "worker", "web"):
            block = re.search(
                rf"^  {service}:.*?(?=^\S|\Z)", out, re.DOTALL | re.MULTILINE
            )
            assert block, f"{service} service block not found"
            assert "healthcheck:" in block.group(0), (
                f"service {service!r} must declare a healthcheck"
            )

    def test_backing_services_have_healthchecks(self) -> None:
        out = _compose_output(profiles=("postgres", "s3"))
        for service in ("db", "s3"):
            block = re.search(
                rf"^  {service}:.*?(?=^\S|\Z)", out, re.DOTALL | re.MULTILINE
            )
            assert block, f"{service} service block not found"
            assert "healthcheck:" in block.group(0), (
                f"service {service!r} must declare a healthcheck"
            )


class TestWebBuildContext:
    """web must build from the repo root and every COPY source must exist."""

    def test_build_context_is_repo_root(self) -> None:
        out = _compose_output()
        contexts = set(re.findall(r"(?m)^\s+context:\s*(.+)$", out))
        assert contexts, "no build contexts found in resolved compose"
        for ctx in contexts:
            resolved = (REPO_ROOT / ctx.strip()).resolve()
            assert resolved == REPO_ROOT, (
                f"build context must be the repo root, got {ctx!r}"
            )

    def test_web_dockerfile_exists_at_declared_path(self) -> None:
        text = COMPOSE.read_text(encoding="utf-8")
        m = re.search(
            r"dockerfile:\s*\$\{OPENDOC_WEB_DOCKERFILE:-([^}]+)\}", text
        )
        assert m, "web dockerfile interpolation not found"
        dockerfile = REPO_ROOT / m.group(1).strip()
        assert dockerfile.is_file(), f"{dockerfile} missing"

    def test_dockerfile_web_copy_sources_exist(self) -> None:
        dockerfile = REPO_ROOT / "infra" / "docker" / "Dockerfile.web"
        for raw in dockerfile.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line.upper().startswith("COPY "):
                continue
            if "--from=" in line:
                continue
            parts = line.split()
            sources = parts[1:-1]
            for src in sources:
                src = src.strip()
                if not src or src.startswith("--"):
                    continue
                # Glob patterns (e.g. *.json) are optional in Docker COPY;
                # only assert literal paths exist.
                if any(ch in src for ch in "*?["):
                    continue
                assert (REPO_ROOT / src).exists(), (
                    f"Dockerfile.web COPY source {src!r} missing from repo root context"
                )
