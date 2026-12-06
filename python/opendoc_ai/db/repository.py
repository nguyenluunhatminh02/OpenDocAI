"""Repository functions. All document/run/artifact reads are workspace-scoped."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import select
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
    """Atomically-ish claim one queued run (SQLite-safe for a single worker)."""
    run = session.scalar(
        select(ProcessingRun)
        .where(ProcessingRun.status == "queued")
        .order_by(ProcessingRun.created_at.asc())
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if run is None:
        return None
    run.status = "processing"
    run.attempt += 1
    run.started_at = datetime.now(timezone.utc)
    session.flush()
    return run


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
