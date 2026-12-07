"""Relational model (Master Plan §12.1).

The canonical document artifact on object storage is the source of truth;
``document_pages``/``document_elements`` are optional derived indexes and are
deliberately NOT created in this MVP (JSONB/artifact read path instead).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from opendoc_ai.db.session import Base

ARTIFACT_TYPES = (
    "canonical_document",
    "markdown",
    "plain_text",
    "extraction",
    "extraction_llm",
    "page_image",
    "table_html",
    "table_csv",
    "asset_crop",
    "manifest",
    "quality_report",
)

# Dynamic per-page image artifacts: pipeline emits ``page_image_pNNNN``
# (e.g. ``page_image_p0001``) when ``render_page_images=True``. The CHECK
# constraint below therefore accepts either a fixed ARTIFACT_TYPES member or
# any ``page_image_p%`` value.
# NOTE: existing SQLite DBs keep the old IN-only constraint until the
# database file is recreated; ``create_all`` applies to new DBs only.


def _uuid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _uuid("ws"))
    name: Mapped[str] = mapped_column(String(255), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    documents: Mapped[list["Document"]] = relationship(back_populates="workspace")


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _uuid("doc"))
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    display_name: Mapped[str] = mapped_column(String(512))
    mime_type: Mapped[str] = mapped_column(String(128))
    file_size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(32), default="uploaded", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)

    workspace: Mapped[Workspace] = relationship(back_populates="documents")
    versions: Mapped[list["DocumentVersion"]] = relationship(back_populates="document")


class DocumentVersion(Base):
    __tablename__ = "document_versions"
    __table_args__ = (UniqueConstraint("document_id", "version_number", name="uq_doc_version"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _uuid("dv"))
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), index=True)
    version_number: Mapped[int] = mapped_column(Integer, default=1, index=True)
    source_object_key: Mapped[str] = mapped_column(String(1024))
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    document: Mapped[Document] = relationship(back_populates="versions")


class ProcessingRun(Base):
    __tablename__ = "processing_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _uuid("run"))
    document_version_id: Mapped[str] = mapped_column(ForeignKey("document_versions.id"), index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    pipeline_profile: Mapped[str] = mapped_column(String(64))
    pipeline_version: Mapped[str] = mapped_column(String(64), default="0.1.0")
    engine_name: Mapped[str] = mapped_column(String(64))
    engine_version: Mapped[str] = mapped_column(String(64))
    config_json: Mapped[str] = mapped_column(Text, default="{}")
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    stage: Mapped[str | None] = mapped_column(String(32), nullable=True)
    completed_pages: Mapped[int] = mapped_column(Integer, default=0)
    total_pages: Mapped[int] = mapped_column(Integer, default=0)
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message_safe: Mapped[str | None] = mapped_column(Text, nullable=True)
    metrics_json: Mapped[str] = mapped_column(Text, default="{}")
    result_key: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)


class Artifact(Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        UniqueConstraint("processing_run_id", "artifact_type", name="uq_run_artifact"),
        CheckConstraint(
            f"artifact_type IN {ARTIFACT_TYPES} OR artifact_type LIKE 'page_image_p%'",
            name="ck_artifacts_artifact_type",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _uuid("art"))
    processing_run_id: Mapped[str] = mapped_column(ForeignKey("processing_runs.id"), index=True)
    artifact_type: Mapped[str] = mapped_column(String(64), index=True)
    object_key: Mapped[str] = mapped_column(String(1024))
    mime_type: Mapped[str] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class ReviewEvent(Base):
    __tablename__ = "review_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _uuid("rev"))
    processing_run_id: Mapped[str] = mapped_column(ForeignKey("processing_runs.id"), index=True)
    element_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewer_id: Mapped[str] = mapped_column(String(64), default="local")
    before_json: Mapped[str] = mapped_column(Text, default="{}")
    after_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class UploadSession(Base):
    """Two-step upload session state (§13.2), stored in the DB so any API
    replica can serve PUT/complete for a session created elsewhere.

    ``workspace_id`` stores the raw workspace header string (no FK): it is
    compared against the principal's workspace before any workspace row is
    guaranteed to exist. ``size_bytes IS NULL`` doubles as the "bytes missing"
    discriminator used by the complete-upload 409 path.
    """

    __tablename__ = "upload_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), index=True)
    filename: Mapped[str] = mapped_column(String(512))
    content_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    quarantine_key: Mapped[str] = mapped_column(String(1024))
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class FieldCorrection(Base):
    """Human or automated field-level correction on a processing run (Phase 3).

    Stores the old value (nullable — first-time fills have none) and the new
    value so corrections are auditable without mutating ``processing_runs``.
    """

    __tablename__ = "field_corrections"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _uuid("fc"))
    run_id: Mapped[str] = mapped_column(ForeignKey("processing_runs.id"), index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    field_name: Mapped[str] = mapped_column(String(255))
    old_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_value: Mapped[str] = mapped_column(Text)
    corrected_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RagChunk(Base):
    """Retrieval chunk derived from a document (Phase 3 RAG).

    ``element_ids_json``/``vector_json`` are JSON-as-text so the schema stays
    portable across SQLite and PostgreSQL without a JSONB dependency.
    """

    __tablename__ = "rag_chunks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _uuid("chk"))
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"))
    run_id: Mapped[str | None] = mapped_column(ForeignKey("processing_runs.id"), nullable=True)
    chunk_index: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    element_ids_json: Mapped[str] = mapped_column(Text, default="[]")
    vector_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DocumentClassification(Base):
    """Document-type classification result (Phase 3)."""

    __tablename__ = "document_classifications"
    __table_args__ = (
        CheckConstraint(
            "method IN ('rules', 'llm')",
            name="ck_document_classifications_method",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _uuid("dc"))
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"))
    run_id: Mapped[str | None] = mapped_column(ForeignKey("processing_runs.id"), nullable=True)
    doc_type: Mapped[str] = mapped_column(String(64))
    confidence: Mapped[float] = mapped_column(Float)
    method: Mapped[str] = mapped_column(String(16))
    evidence_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
