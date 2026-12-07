"""Repository functions. All document/run/artifact reads are workspace-scoped."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from opendoc_ai.db.models import (
    Artifact,
    Document,
    DocumentVersion,
    ProcessingRun,
    ReviewEvent,
    Workspace,
)

TERMINAL_STATUSES = {"succeeded", "failed", "cancelled"}


def ensure_workspace(session: Session, name: str = "default") -> Workspace:
    ws = session.scalar(select(Workspace).where(Workspace.name == name))
    if ws is None:
        ws = Workspace(name=name)
        # Savepoint so a lost create race (unique name) rolls back only this
        # insert, not other uncommitted work in the caller's session.
        try:
            with session.begin_nested():
                session.add(ws)
                session.flush()
        except IntegrityError:
            ws = session.scalar(select(Workspace).where(Workspace.name == name))
            if ws is None:
                raise
    return ws


def get_document(session: Session, document_id: str, workspace_id: str) -> Document | None:
    # Soft-deleted documents are treated as absent: get_document feeds
    # GET detail, GET runs, and POST process — all of which must 404 for
    # a doc whose deleted_at is set (list_documents already filters).
    return session.scalar(
        select(Document).where(
            Document.id == document_id,
            Document.workspace_id == workspace_id,
            Document.deleted_at.is_(None),
        )
    )


def list_documents(session: Session, workspace_id: str, limit: int = 50, offset: int = 0) -> list[Document]:
    return list(
        session.scalars(
            select(Document)
            .where(Document.workspace_id == workspace_id, Document.deleted_at.is_(None))
            .order_by(Document.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    )


def latest_version(session: Session, document_id: str) -> DocumentVersion | None:
    return session.scalar(
        select(DocumentVersion)
        .where(DocumentVersion.document_id == document_id)
        .order_by(DocumentVersion.version_number.desc())
        .limit(1)
    )


def get_run(session: Session, run_id: str, workspace_id: str) -> ProcessingRun | None:
    return session.scalar(
        select(ProcessingRun).where(
            ProcessingRun.id == run_id, ProcessingRun.workspace_id == workspace_id
        )
    )


def is_run_document_deleted(session: Session, run: ProcessingRun) -> bool:
    """Check if the parent document of a run has been soft-deleted.

    Traverses run -> document_version -> document and checks deleted_at.
    Returns False if the version or document is missing (defensive).
    """
    version = session.get(DocumentVersion, run.document_version_id)
    if version is None:
        return False
    doc = session.get(Document, version.document_id)
    return doc is not None and doc.deleted_at is not None


def list_runs(session: Session, document_id: str, workspace_id: str) -> list[ProcessingRun]:
    version_ids = [
        v.id
        for v in session.scalars(select(DocumentVersion).where(DocumentVersion.document_id == document_id))
    ]
    if not version_ids:
        return []
    return list(
        session.scalars(
            select(ProcessingRun)
            .where(
                ProcessingRun.document_version_id.in_(version_ids),
                ProcessingRun.workspace_id == workspace_id,
            )
            .order_by(ProcessingRun.created_at.desc())
        )
    )


def claim_next_run(session: Session) -> ProcessingRun | None:
    """Atomically claim the oldest queued run.

    ``SELECT ... FOR UPDATE SKIP LOCKED`` is a no-op on SQLite: the dialect
    drops the clause, so two workers could read the same queued row and both
    mark it processing. The claim is therefore made optimistic and portable:

    1. SELECT the oldest queued run (``FOR UPDATE SKIP LOCKED`` still helps
       PostgreSQL skip rows a peer already locked).
    2. UPDATE ... WHERE id = ? AND status = 'queued' and require rowcount == 1.
    3. On rowcount == 0 another worker won the race; re-read and retry.

    Works identically on SQLite and PostgreSQL; the row is claimed exactly once.
    """
    for _ in range(10):
        run = session.scalar(
            select(ProcessingRun)
            .where(ProcessingRun.status == "queued")
            .order_by(ProcessingRun.created_at.asc())
            .limit(1)
            .with_for_update(skip_locked=True)  # honoured on PostgreSQL only
        )
        if run is None:
            return None

        # Optimistic claim: the WHERE status='queued' guard is the mutex.
        result = session.execute(
            update(ProcessingRun)
            .where(ProcessingRun.id == run.id, ProcessingRun.status == "queued")
            .values(
                status="processing",
                attempt=ProcessingRun.attempt + 1,
                started_at=datetime.now(timezone.utc),
            )
            # Sync the identity map ourselves (below) instead of relying on
            # RETURNING/evaluate strategies that differ per backend.
            .execution_options(synchronize_session=False)
        )
        # Drop the pre-claim snapshot so the returned object reflects the
        # UPDATE, and so a lost race re-reads the winner's committed state.
        session.expire(run)
        if result.rowcount == 1:
            session.refresh(run)
            return run
        # Lost the race to another worker: loop and pick the next candidate.
    return None


def add_artifact(
    session: Session,
    run_id: str,
    artifact_type: str,
    object_key: str,
    mime_type: str,
    size_bytes: int,
    checksum: str | None = None,
) -> Artifact:
    existing = session.scalar(
        select(Artifact).where(
            Artifact.processing_run_id == run_id, Artifact.artifact_type == artifact_type
        )
    )
    if existing is not None:
        existing.object_key = object_key
        existing.mime_type = mime_type
        existing.size_bytes = size_bytes
        existing.checksum = checksum
        return existing
    artifact = Artifact(
        processing_run_id=run_id,
        artifact_type=artifact_type,
        object_key=object_key,
        mime_type=mime_type,
        size_bytes=size_bytes,
        checksum=checksum,
    )
    session.add(artifact)
    return artifact


def artifacts_for_run(session: Session, run_id: str) -> list[Artifact]:
    return list(session.scalars(select(Artifact).where(Artifact.processing_run_id == run_id)))


def add_review_event(
    session: Session, run_id: str, element_id: str | None, before: dict, after: dict, reviewer: str = "local"
) -> ReviewEvent:
    event = ReviewEvent(
        processing_run_id=run_id,
        element_id=element_id,
        reviewer_id=reviewer,
        before_json=json.dumps(before, ensure_ascii=False),
        after_json=json.dumps(after, ensure_ascii=False),
    )
    session.add(event)
    return event
