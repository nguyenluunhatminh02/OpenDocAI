"""claim_next_run must never hand the same queued run to two workers.

SQLite ignores ``SELECT ... FOR UPDATE SKIP LOCKED``: the dialect drops the
clause entirely, so a plain SELECT + ORM UPDATE lets two threads read the same
queued row and both mark it processing (attempt incremented twice, pipeline
run twice). ``claim_next_run`` therefore claims optimistically — SELECT, then
``UPDATE ... WHERE id = ? AND status = 'queued'`` requiring ``rowcount == 1``,
retrying on a lost race — which is atomic on both SQLite and PostgreSQL.

These tests run two real threads against one SQLite queue and assert each run
is claimed exactly once.
"""

from __future__ import annotations

import threading

from sqlalchemy import select

from opendoc_ai.db import get_session, init_db
from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
from opendoc_ai.db.repository import claim_next_run, ensure_workspace

_BARRIER_TIMEOUT = 30.0


def _seed_runs(count: int) -> list[str]:
    """Create ``count`` queued runs, one per document/version."""
    init_db()
    with get_session() as session:
        ensure_workspace(session)
    run_ids: list[str] = []
    with get_session() as session:
        ws = ensure_workspace(session)
        for i in range(count):
            run_id = f"run_c_{i}"
            doc_id = f"doc_c_{i}"
            session.add(
                Document(
                    id=doc_id,
                    workspace_id=ws.id,
                    display_name=f"{doc_id}.pdf",
                    mime_type="application/pdf",
                    file_size_bytes=1,
                    sha256="0" * 64,
                    status="queued",
                )
            )
            session.add(
                DocumentVersion(
                    id=f"dv_{doc_id}",
                    document_id=doc_id,
                    version_number=1,
                    source_object_key=f"validated/{ws.id}/{doc_id}/source.pdf",
                    sha256="0" * 64,
                    page_count=1,
                )
            )
            session.add(
                ProcessingRun(
                    id=run_id,
                    document_version_id=f"dv_{doc_id}",
                    workspace_id=ws.id,
                    pipeline_profile="balanced-v1",
                    engine_name="pipeline",
                    engine_version="0.1.0",
                    status="queued",
                    total_pages=1,
                )
            )
            run_ids.append(run_id)
    return run_ids


def test_two_threads_cannot_claim_the_same_single_run(isolated_env):
    """Exactly one of two simultaneous claimers wins a single queued run."""
    (run_id,) = _seed_runs(1)

    barrier = threading.Barrier(2)
    results: list[str | None] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker() -> None:
        try:
            with get_session() as session:
                # Both threads pass the barrier before any claim SQL runs, so
                # their SELECTs observe the same queued row.
                barrier.wait(timeout=_BARRIER_TIMEOUT)
                run = claim_next_run(session)
                claimed_id = None if run is None else run.id
                # Capture in-memory state while the session is still open.
                claimed_attempt = None if run is None else run.attempt
                claimed_status = None if run is None else run.status
            with lock:
                results.append(claimed_id)
                if claimed_id is not None:
                    results_attempt.append(claimed_attempt)
                    results_status.append(claimed_status)
        except BaseException as exc:  # noqa: BLE001 - surfaced via assert below
            with lock:
                errors.append(exc)

    results_attempt: list[int] = []
    results_status: list[str] = []

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=_BARRIER_TIMEOUT + 30)

    assert not errors, f"worker raised: {errors!r}"
    assert all(not t.is_alive() for t in threads), "claim thread hung"
    assert len(results) == 2, f"both threads must report a result: {results!r}"

    winners = [r for r in results if r is not None]
    assert len(winners) == 1, f"run claimed by both threads: {results!r}"
    assert winners[0] == run_id
    # The winner sees its own increment; a double claim would show attempt 2.
    assert results_attempt == [1], f"attempt not incremented exactly once: {results_attempt!r}"
    assert results_status == ["processing"]

    # Persisted state agrees: claimed once, attempt == 1.
    with get_session() as session:
        row = session.scalar(select(ProcessingRun).where(ProcessingRun.id == run_id))
        assert row is not None
        assert row.status == "processing"
        assert row.attempt == 1
        assert row.started_at is not None


def test_two_threads_drain_queue_without_duplicate_claims(isolated_env):
    """Two threads draining N queued runs claim every run exactly once."""
    n_runs = 6
    run_ids = set(_seed_runs(n_runs))

    # Each thread performs exactly n_runs claim rounds (total attempts 2 * n_runs
    # >= n_runs), so both threads always reach every barrier round.
    rounds = n_runs
    barrier = threading.Barrier(2)
    claimed: list[str] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker() -> None:
        try:
            for _ in range(rounds):
                barrier.wait(timeout=_BARRIER_TIMEOUT)
                with get_session() as session:
                    run = claim_next_run(session)
                    if run is not None:
                        with lock:
                            claimed.append(run.id)
        except BaseException as exc:  # noqa: BLE001 - surfaced via assert below
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=_BARRIER_TIMEOUT + 30)

    assert not errors, f"worker raised: {errors!r}"
    assert all(not t.is_alive() for t in threads), "claim thread hung"
    assert len(claimed) == n_runs, f"expected {n_runs} claims, got {claimed!r}"
    assert len(set(claimed)) == n_runs, f"run claimed twice: {claimed!r}"
    assert set(claimed) == run_ids, f"wrong runs claimed: {sorted(claimed)!r}"

    # Every run is processing with attempt == 1 (never double-incremented).
    with get_session() as session:
        rows = list(session.scalars(select(ProcessingRun)))
        assert len(rows) == n_runs
        assert all(r.status == "processing" for r in rows)
        assert all(r.attempt == 1 for r in rows)
        assert all(r.started_at is not None for r in rows)


def test_claim_next_run_returns_none_when_queue_empty(isolated_env):
    """A second claim on the same (now processing) run finds nothing queued."""
    (run_id,) = _seed_runs(1)

    with get_session() as session:
        first = claim_next_run(session)
        assert first is not None and first.id == run_id
        assert first.status == "processing"
        assert first.attempt == 1

    with get_session() as session:
        assert claim_next_run(session) is None

    with get_session() as session:
        row = session.scalar(select(ProcessingRun).where(ProcessingRun.id == run_id))
        assert row is not None
        assert row.attempt == 1, "re-claim must not increment attempt again"
