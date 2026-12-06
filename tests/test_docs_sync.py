"""Docs-vs-code sync tests.

Keeps docs/architecture/overview.md, docs/guides/api.md, and README.md
honest against the runtime wiring in app.py / worker.py / factory.py.

Two layers:
  (A) Code anchors -- the source still mounts SSE, conditionally installs
      ApiKeyMiddleware on OPENDOC_API_KEY, wraps EncryptedObjectStore when a
      key is set, calls run_with_limits / get_worker_metrics, and mounts
      MetricsMiddleware + the metrics router. If the code regresses, this
      fails before the doc assertions can go stale silently.
  (B) Doc assertions -- forbidden stale phrases are ABSENT and key mechanism
      names are PRESENT. Assertions are substring-based and tolerant of
      rewording (absence of specific false claims + presence of mechanism
      names), not exact sentence matching.

Pattern precedent: tests/test_security_guide.py, test_metrics_runbook.py,
test_storage_guide.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_PY = REPO_ROOT / "python" / "opendoc_ai" / "api" / "app.py"
WORKER_PY = REPO_ROOT / "python" / "opendoc_ai" / "workers" / "worker.py"
QUEUE_CONSUMER_PY = REPO_ROOT / "python" / "opendoc_ai" / "workers" / "queue_consumer.py"
FACTORY_PY = REPO_ROOT / "python" / "opendoc_ai" / "storage" / "factory.py"

OVERVIEW_MD = REPO_ROOT / "docs" / "architecture" / "overview.md"
API_MD = REPO_ROOT / "docs" / "guides" / "api.md"
README_MD = REPO_ROOT / "README.md"


def _read(path: Path) -> str:
    if not path.exists():
        pytest.skip(f"missing file: {path}")
    return path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# (A) Code anchors -- these facts must hold for the docs to be accurate.
# ---------------------------------------------------------------------------


def test_code_anchors_still_true() -> None:
    app_src = _read(APP_PY)
    worker_src = _read(WORKER_PY)
    queue_src = _read(QUEUE_CONSUMER_PY)
    factory_src = _read(FACTORY_PY)

    # SSE router included when importable.
    assert "from opendoc_ai.api.sse import" in app_src
    assert "_SSE_ROUTER" in app_src
    assert "app.include_router(_SSE_ROUTER)" in app_src

    # ApiKeyMiddleware added only when OPENDOC_API_KEY is set.
    assert "from opendoc_ai.api.auth import ApiKeyMiddleware" in app_src
    assert 'os.environ.get("OPENDOC_API_KEY"' in app_src
    assert "app.add_middleware(_AUTH_MIDDLEWARE)" in app_src

    # Metrics middleware + metrics router mounted.
    assert "MetricsMiddleware" in app_src
    assert "app.include_router(_METRICS_ROUTER)" in app_src
    assert "app.add_middleware(_METRICS_MIDDLEWARE)" in app_src

    # API uses get_store() (which wraps EncryptedObjectStore when key set).
    assert "from opendoc_ai.storage.factory import get_store" in app_src
    assert "get_store()" in app_src

    # factory wraps EncryptedObjectStore when settings.encryption_key is set.
    assert "EncryptedObjectStore" in factory_src
    assert "settings.encryption_key" in factory_src

    # Worker (and queue_consumer) call run_with_limits and get_worker_metrics.
    assert "run_with_limits" in worker_src
    assert "get_worker_metrics" in worker_src
    assert "run_with_limits" in queue_src
    assert "get_worker_metrics" in queue_src

    # Worker uses get_store for storage (encryption path).
    assert "from opendoc_ai.storage.factory import get_store" in worker_src


# ---------------------------------------------------------------------------
# (B) Doc assertions -- stale claims must be gone; mechanisms must appear.
# ---------------------------------------------------------------------------

OVERVIEW_FORBIDDEN = [
    "NOT mounted in the served app",
    "not mounted in `app.py`",
    "run_with_limits is NOT called",
    "run_with_limits` never called",
    "never calls it",
    "not imported by `app.py`",
    "The API is open",
    "Worker never records",
    "Neither API nor worker",
    "Worker runs `run_pipeline` in-process",
]

OVERVIEW_REQUIRED = [
    "run_with_limits",
    "get_worker_metrics",
    "OPENDOC_API_KEY",
    "sse",  # SSE mentioned as mounted
]


def test_overview_md_no_stale_claims() -> None:
    text = _read(OVERVIEW_MD)
    for phrase in OVERVIEW_FORBIDDEN:
        assert phrase not in text, (
            f"overview.md still contains stale claim: {phrase!r}"
        )
    for anchor in OVERVIEW_REQUIRED:
        assert anchor in text, (
            f"overview.md missing mechanism anchor: {anchor!r}"
        )


API_MD_FORBIDDEN = [
    "Not mounted by default",
    "not mounted in the served app",
]

API_MD_REQUIRED = [
    "mounted by default",
    "sse_router",  # or "include_router" describing default mount
]


def test_api_md_sse_mounted() -> None:
    text = _read(API_MD)
    for phrase in API_MD_FORBIDDEN:
        assert phrase not in text, (
            f"api.md still contains stale claim: {phrase!r}"
        )
    # Must state the SSE endpoint is mounted by default (app includes router).
    assert any(anchor in text for anchor in API_MD_REQUIRED), (
        "api.md must state the SSE endpoint is mounted by default / "
        "app includes sse_router"
    )


README_FORBIDDEN = [
    "not yet wired into storage put/get",
    "does **not** call encrypt yet",
]

README_REQUIRED = [
    "EncryptedObjectStore",
    "get_store",
]


def test_readme_encryption_wired() -> None:
    text = _read(README_MD)
    for phrase in README_FORBIDDEN:
        assert phrase not in text, (
            f"README.md still contains stale claim: {phrase!r}"
        )
    for anchor in README_REQUIRED:
        assert anchor in text, (
            f"README.md missing encryption wiring anchor: {anchor!r}"
        )
    # OPENDOC_ENCRYPTION_KEY must still be mentioned as the trigger.
    assert "OPENDOC_ENCRYPTION_KEY" in text
