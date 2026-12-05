"""Parser crash isolation tests (Master Plan §17.3).

Proves:
(a) run_with_limits kills a sleep-past-timeout function (ok=False).
(b) memory limit: allocating ~300MB with max_memory_mb=100 dies or is denied
    (skip if RLIMIT unsupported on platform).
(c) poison detection: monkeypatch run_pipeline to always raise the same
    exception; process same (run_id, sha256) twice; after poison threshold
    the run stops retrying.

Each test <=15s.
"""

from __future__ import annotations

import hashlib
import platform
import time

import pytest

import opendoc_ai.config as config
import opendoc_ai.db.session as db_session
from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun, Workspace
from opendoc_ai.db.repository import ensure_workspace
from opendoc_ai.security.sandbox import run_with_limits
from opendoc_ai.storage.local import LocalObjectStore
from opendoc_ai.workers import worker as worker_module

# RLIMIT_AS only exists where the sandbox module can actually apply it.
try:
    import resource as _resource

    _RLIMIT_AS_SUPPORTED = platform.system() == "Linux" and hasattr(_resource, "RLIMIT_AS")
except ImportError:  # pragma: no cover - non-POSIX platform
    _RLIMIT_AS_SUPPORTED = False


# --- Module-level callables (must be picklable under spawn context) ---


def _sleep_past_timeout() -> str:
    """Sleep longer than any reasonable timeout."""
    time.sleep(10.0)
    return "should-not-reach"


def _allocate_300mb() -> str:
    """Allocate ~300MB; must fail under max_memory_mb=100."""
    data = bytearray(300 * 1024 * 1024)
    return f"allocated {len(data)} bytes"


# --- Fixtures ---


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Per-test environment with fresh DB and worker state."""
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("OPENDOC_ENABLE_OCR", "false")
    monkeypatch.setenv("OPENDOC_WORKER_POISON_THRESHOLD", "2")
    monkeypatch.setenv("OPENDOC_WORKER_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("OPENDOC_WORKER_MAX_MEMORY_MB", "256")
    monkeypatch.setenv("OPENDOC_WORKER_MAX_CPU_SECONDS", "5")

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    worker_module._failure_counts.clear()

    init_db()
    with get_session() as session:
        ensure_workspace(session)

    store = LocalObjectStore(config.get_settings().data_dir / "objects")
    yield store

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None


def _ingest(store: LocalObjectStore, name: str, *, workspace_name: str = "default"):
    """Seed workspace/document/version/run rows with source bytes."""
    from pathlib import Path

    FIXTURES = Path(__file__).parent / "fixtures"
    data = (FIXTURES / name).read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    key = f"sources/{name}"
    store.put(key, data, content_type="application/pdf")

    with get_session() as session:
        ws = session.query(Workspace).filter(Workspace.name == workspace_name).one()
        doc = Document(
            workspace_id=ws.id,
            display_name=name,
            mime_type="application/pdf",
            file_size_bytes=len(data),
            sha256=sha,
            status="uploaded",
        )
        session.add(doc)
        session.flush()
        version = DocumentVersion(
            document_id=doc.id,
            version_number=1,
            source_object_key=key,
            sha256=sha,
            page_count=0,
        )
        session.add(version)
        session.flush()
        run = ProcessingRun(
            document_version_id=version.id,
            workspace_id=ws.id,
            pipeline_profile="balanced-v1",
            engine_name="pipeline",
            engine_version="0.1.0",
            status="queued",
        )
        session.add(run)
        session.flush()
        run_id = run.id
        doc_id = doc.id
    return run_id, doc_id


def _run_status(run_id: str) -> tuple[str, str | None, str | None]:
    with get_session() as session:
        run = session.get(ProcessingRun, run_id)
        return run.status, run.error_code, run.error_message_safe


# --- Tests ---


class TestParserCrashIsolation:
    """§17.3: sandbox kills runaway processes, caps memory, detects poison."""

    def test_timeout_kills_sleep_function(self) -> None:
        """(a) run_with_limits kills a sleep-past-timeout function (ok=False)."""
        ok, error = run_with_limits(_sleep_past_timeout, timeout_s=1.0)
        assert ok is False
        assert isinstance(error, str)
        assert "TIMEOUT" in error

    @pytest.mark.skipif(
        not _RLIMIT_AS_SUPPORTED,
        reason="RLIMIT_AS unsupported on this platform",
    )
    def test_memory_cap_blocks_large_allocation(self) -> None:
        """(b) allocating ~300MB with max_memory_mb=100 dies or is denied."""
        ok, error = run_with_limits(_allocate_300mb, timeout_s=10.0, max_memory_mb=100)
        assert ok is False
        assert isinstance(error, str)
        # Denied (MemoryError reported), killed (KILLED/TIMEOUT), or the child
        # died outright under the cap before it could report (UNKNOWN) -- all
        # acceptable forms of "dies or is denied".
        assert any(
            marker in error
            for marker in ("MemoryError", "KILLED", "TIMEOUT", "UNKNOWN", "CPU_LIMIT")
        ), f"unexpected sandbox failure output: {error!r}"

    def test_poison_detection_stops_retry(self, env, monkeypatch) -> None:
        """(c) monkeypatch run_pipeline to always raise; after poison threshold
        the run stops retrying and is marked failed with POISON_MESSAGE."""
        store = env
        run_id, _ = _ingest(store, "simple.pdf")

        # Get the sha256 for this run
        with get_session() as session:
            run = session.get(ProcessingRun, run_id)
            version = session.get(DocumentVersion, run.document_version_id)
            sha256 = version.sha256

        # Monkeypatch run_pipeline to always raise the same exception
        def always_fail(*args, **kwargs):
            raise RuntimeError("deterministic pipeline crash")

        monkeypatch.setattr(worker_module, "run_pipeline", always_fail)

        # First attempt: should fail and requeue
        assert worker_module.process_one(store) is True
        s1, code1, _ = _run_status(run_id)
        assert s1 == "queued", f"expected queued after first failure, got {s1}"
        assert (run_id, sha256) in worker_module._failure_counts
        assert worker_module._failure_counts[(run_id, sha256)] == 1

        # Second attempt: should hit poison threshold and mark failed
        assert worker_module.process_one(store) is True
        s2, code2, msg2 = _run_status(run_id)
        assert s2 == "failed", f"expected failed after poison threshold, got {s2}"
        assert code2 == "POISON_MESSAGE"
        assert msg2 and "reparse stopped" in msg2.lower()
        # Counter should be cleared after terminal failure
        assert (run_id, sha256) not in worker_module._failure_counts

        # (c) after poison threshold the run stops retrying: a further
        # process_one must not claim it again (status stays failed).
        assert worker_module.process_one(store) is False
        s3, code3, _ = _run_status(run_id)
        assert s3 == "failed"
        assert code3 == "POISON_MESSAGE"
