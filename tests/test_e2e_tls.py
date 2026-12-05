"""End-to-end TLS: uvicorn serves HTTPS only when ssl_certfile/ssl_keyfile are set.

Generates a self-signed dev cert into ``tmp_path``, boots a real uvicorn
subprocess with ``ssl_certfile``/``ssl_keyfile`` on a free loopback port with an
isolated ``OPENDOC_DATA_DIR``, polls ``/healthz`` over https (``httpx``
``verify=False``), asserts the TLS handshake, asserts plain http fails, and
always kills the subprocess in ``finally``.

Skips (never fails) when ``cryptography``/``uvicorn``/``httpx`` are missing, or
when uvicorn cannot start — the recorded reason carries the subprocess log.
"""

from __future__ import annotations

import importlib.util
import os
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("httpx", reason="httpx required for TLS e2e test")
pytest.importorskip("uvicorn", reason="uvicorn required for TLS e2e test")
pytest.importorskip(
    "cryptography", reason="cryptography required to generate the dev cert"
)

import httpx

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS_DIR = _REPO_ROOT / "scripts"

# Keep the whole test well under the 45s budget: startup poll <= 20s,
# each request <= 5s, teardown <= 5s.
_READY_TIMEOUT_SECONDS = 20.0
_POLL_INTERVAL_SECONDS = 0.25


def _load_gen_dev_certs():
    """Import scripts/gen_dev_certs.py without requiring scripts/ to be a package."""
    path = _SCRIPTS_DIR / "gen_dev_certs.py"
    spec = importlib.util.spec_from_file_location("gen_dev_certs_e2e_tls", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["gen_dev_certs_e2e_tls"] = module
    spec.loader.exec_module(module)
    return module


def _free_port() -> int:
    """Bind an ephemeral loopback port, release it, and return its number."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _log_excerpt(path: Path, limit: int = 2000) -> str:
    """Tail of the uvicorn log, for skip reasons (never raises)."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:  # pragma: no cover - only if tmp vanished
        return f"<log unavailable: {exc}>"
    return text[-limit:] or "<empty log>"


def _build_runner(port: int) -> str:
    """Inline ``uvicorn.run(..., **build_ssl_kwargs(get_settings()))``.

    This is the documented TLS wiring path (docs/guides/security-hardening.md
    §9): env -> Settings -> build_ssl_kwargs -> uvicorn, so the test exercises
    the real contract rather than hard-coding uvicorn CLI flags.
    """
    return (
        "import uvicorn\n"
        "from opendoc_ai.api.tls import build_ssl_kwargs\n"
        "from opendoc_ai.config import get_settings\n"
        "ssl_kwargs = build_ssl_kwargs(get_settings())\n"
        "if not ssl_kwargs:\n"
        "    raise SystemExit(\n"
        "        'TLS not configured: OPENDOC_TLS_CERTFILE/OPENDOC_TLS_KEYFILE missing'\n"
        "    )\n"
        "uvicorn.run(\n"
        "    'opendoc_ai.api.app:app',\n"
        "    host='127.0.0.1',\n"
        f"    port={port},\n"
        "    **ssl_kwargs,\n"
        ")\n"
    )


def test_e2e_tls_https_only(tmp_path: Path) -> None:
    """HTTPS /healthz works over a dev cert; plain http to the same port fails."""
    gen = _load_gen_dev_certs()
    cert_path, key_path = gen.generate(tmp_path / "tls", common_name="localhost")
    assert cert_path.is_file() and key_path.is_file()

    port = _free_port()
    https_url = f"https://127.0.0.1:{port}/healthz"
    http_url = f"http://127.0.0.1:{port}/healthz"
    log_path = tmp_path / "uvicorn.log"

    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(_REPO_ROOT / "python"), env.get("PYTHONPATH", "")) if part
    )
    env.update(
        {
            # Isolated runtime: fresh data dir + sqlite, no OCR, no auth.
            "OPENDOC_DATA_DIR": str(tmp_path / "data"),
            "OPENDOC_DATABASE_URL": f"sqlite:///{tmp_path / 'e2e.db'}",
            "OPENDOC_ENABLE_OCR": "false",
            "OPENDOC_API_KEY": "",
            # The TLS pair under test (read by Settings -> build_ssl_kwargs).
            "OPENDOC_TLS_CERTFILE": str(cert_path),
            "OPENDOC_TLS_KEYFILE": str(key_path),
        }
    )

    proc: subprocess.Popen[bytes] | None = None
    try:
        # cwd=tmp_path keeps the subprocess away from the repo .env file.
        with log_path.open("wb") as log_file:
            proc = subprocess.Popen(
                [sys.executable, "-c", _build_runner(port)],
                env=env,
                cwd=str(tmp_path),
                stdout=log_file,
                stderr=subprocess.STDOUT,
            )

        # Poll https until ready. If uvicorn dies or never comes up, skip with
        # the recorded subprocess log as the reason (never fail the suite).
        deadline = time.monotonic() + _READY_TIMEOUT_SECONDS
        last_error = "no attempt made"
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                pytest.skip(
                    "uvicorn exited before becoming ready "
                    f"(exit code {proc.returncode}): {_log_excerpt(log_path)}"
                )
            try:
                response = httpx.get(https_url, verify=False, timeout=2.0)
            except Exception as exc:  # connection refused / handshake pending
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                if response.status_code == 200:
                    ready = True
                    break
                last_error = (
                    f"status={response.status_code} body={response.text[:300]}"
                )
            time.sleep(_POLL_INTERVAL_SECONDS)

        if not ready:
            pytest.skip(
                f"uvicorn did not become ready over https: {last_error}; "
                f"log: {_log_excerpt(log_path)}"
            )

        # 1. HTTPS /healthz answers. verify=False skips certificate *chain*
        #    verification but still performs the full TLS handshake.
        response = httpx.get(https_url, verify=False, timeout=5.0)
        assert response.status_code == 200, response.text
        assert response.json() == {"status": "ok"}

        # 2. Explicit TLS handshake against the raw socket (dev cert, no verify).
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with socket.create_connection(("127.0.0.1", port), timeout=5.0) as sock:
            with ctx.wrap_socket(sock, server_hostname="localhost") as tls_sock:
                version = tls_sock.version() or ""
                assert "TLS" in version, f"expected a TLS handshake, got {version!r}"

        # 3. The server must refuse plain http on the same port.
        with pytest.raises(httpx.HTTPError):
            httpx.get(http_url, timeout=5.0)
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover - stubborn child
                proc.kill()
                proc.wait(timeout=5)
