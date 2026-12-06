"""Regression guard: docs-vs-code drift fix (SSE/auth/sandbox/metrics/encryption).

Fails if the documentation fix is reverted, i.e. if
docs/architecture/overview.md, docs/guides/api.md, or README.md go back to
claiming things the runtime contradicts:

  * overview.md says the SSE router / ApiKeyMiddleware are NOT mounted, that
    run_with_limits / get_worker_metrics / configure_logging are never called;
  * api.md says the SSE endpoint is "Not mounted by default" and tells readers
    to manually include_router it;
  * README.md says at-rest encryption is "not yet wired into storage put/get".

Also pins the code anchors those doc claims describe, so a code regression
(which would re-stalify the docs) fails here too.

Independent of tests/test_docs_sync.py (separate file, separate assertions).
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

OVERVIEW_MD = REPO_ROOT / "docs" / "architecture" / "overview.md"
API_MD = REPO_ROOT / "docs" / "guides" / "api.md"
README_MD = REPO_ROOT / "README.md"

APP_PY = REPO_ROOT / "python" / "opendoc_ai" / "api" / "app.py"
WORKER_PY = REPO_ROOT / "python" / "opendoc_ai" / "workers" / "worker.py"
QUEUE_CONSUMER_PY = REPO_ROOT / "python" / "opendoc_ai" / "workers" / "queue_consumer.py"
FACTORY_PY = REPO_ROOT / "python" / "opendoc_ai" / "storage" / "factory.py"


def _read(path: Path) -> str:
    assert path.exists(), f"expected file to exist: {path}"
    return path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Code anchors -- the facts the fixed docs describe must remain true.
# ---------------------------------------------------------------------------


def test_app_mounts_sse_and_conditional_apikey_middleware() -> None:
    src = _read(APP_PY)
    # SSE router included when the module imports.
    assert "from opendoc_ai.api.sse import" in src
    assert "app.include_router(_SSE_ROUTER)" in src
    # ApiKeyMiddleware installed only when OPENDOC_API_KEY is set.
    assert "from opendoc_ai.api.auth import ApiKeyMiddleware" in src
    assert 'os.environ.get("OPENDOC_API_KEY"' in src
    assert "app.add_middleware(_AUTH_MIDDLEWARE)" in src
    # Metrics middleware + router mounted.
    assert "MetricsMiddleware" in src
    assert "app.include_router(_METRICS_ROUTER)" in src
    # API storage goes through get_store() (encryption wrap point).
    assert "from opendoc_ai.storage.factory import get_store" in src
    assert "get_store()" in src


def test_worker_and_queue_wire_sandbox_metrics_store() -> None:
    worker_src = _read(WORKER_PY)
    queue_src = _read(QUEUE_CONSUMER_PY)
    for name, src in (("worker.py", worker_src), ("queue_consumer.py", queue_src)):
        assert "run_with_limits" in src, f"{name} must call run_with_limits"
        assert "get_worker_metrics" in src, f"{name} must record get_worker_metrics"
    # Worker uses the factory store (encryption path) and observability.
    assert "from opendoc_ai.storage.factory import get_store" in worker_src
    assert "configure_logging" in worker_src
    assert "log_event" in worker_src


def test_factory_wraps_encrypted_object_store() -> None:
    src = _read(FACTORY_PY)
    assert "def get_store" in src
    assert "EncryptedObjectStore" in src
    assert "settings.encryption_key" in src


# ---------------------------------------------------------------------------
# overview.md -- stale "not wired" claims must stay gone.
# ---------------------------------------------------------------------------


def test_overview_has_no_stale_not_mounted_claims() -> None:
    text = _read(OVERVIEW_MD)
    stale = [
        "NOT mounted in the served app",
        "**No** -- not imported by `app.py`",
        "**No** -- not mounted in `app.py`",
        "**No** -- worker never calls it",
        "**No** -- `run_with_limits` never called",
        "**No** -- neither API nor worker calls it",
        "The API is open;",
        "live status stream. Not mounted",
        "Worker runs `run_pipeline` in-process",
        "Worker never records",
    ]
    for claim in stale:
        assert claim not in text, f"overview.md reintroduced stale claim: {claim!r}"


def test_overview_documents_current_wiring() -> None:
    text = _read(OVERVIEW_MD)
    # SSE + auth: conditional / included when importable.
    assert "sse_router included when importable" in text
    assert "ApiKeyMiddleware" in text
    assert "OPENDOC_API_KEY" in text
    assert "**Conditional**" in text  # Auth layer row status
    # Sandbox: worker runs a sandboxed child.
    assert "sandboxed child via run_with_limits" in text
    # Worker metrics wired.
    assert "get_worker_metrics()" in text
    # Observability wired in the worker.
    assert "configure_logging" in text and "log_event" in text
    # SSE marked mounted in the layers table.
    assert "mounted when importable" in text


# ---------------------------------------------------------------------------
# api.md -- SSE must be documented as mounted by default.
# ---------------------------------------------------------------------------


def test_api_md_sse_mounted_by_default() -> None:
    text = _read(API_MD)
    assert "Not mounted by default" not in text, (
        "api.md reverted to claiming SSE is not mounted by default"
    )
    # The manual include_router recipe must not be presented as the way to
    # enable SSE (it is mounted automatically).
    assert "from opendoc_ai.api.sse import router as sse_router" not in text
    # Positive statement of the actual behavior.
    assert "mounted by" in text.lower()
    assert "sse_router" in text
    assert "app.py` includes `sse_router`" in text or "includes `sse_router`" in text


# ---------------------------------------------------------------------------
# README.md -- at-rest encryption must be documented as wired.
# ---------------------------------------------------------------------------


def test_readme_encryption_rows_document_wiring() -> None:
    text = _read(README_MD)
    # Stale gap-audit / status-table claims must stay gone.
    assert "not yet wired into storage put/get" not in text
    assert "storage put/get does **not** call encrypt yet" not in text
    # Both fixed rows must describe the real mechanism.
    assert "EncryptedObjectStore" in text
    assert "get_store()" in text
    assert "OPENDOC_ENCRYPTION_KEY" in text
    # Status table row (feature matrix) and gap-audit row (§17.6) both present.
    assert "storage/factory.get_store()` wraps the store in `EncryptedObjectStore`" in text
    assert "§17.6" in text
    assert "put/get are encrypted" in text
