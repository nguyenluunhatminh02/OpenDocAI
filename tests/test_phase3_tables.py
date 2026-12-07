"""Phase 3 schema: field_corrections, rag_chunks, document_classifications.

Verifies the models ship on Base.metadata, that ``ensure_schema`` /
``init_db`` create the physical tables, and that migration version 2 is
registered and recorded.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from opendoc_ai.db.migrations import MIGRATIONS, current_version, ensure_schema

PHASE3_TABLES = ("field_corrections", "rag_chunks", "document_classifications")


@pytest.fixture
def temp_db():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "phase3.db"
        engine = create_engine(f"sqlite:///{db_path}", future=True)
        yield engine
        engine.dispose()


def test_phase3_models_registered_on_metadata():
    from opendoc_ai.db.models import DocumentClassification, FieldCorrection, RagChunk
    from opendoc_ai.db.session import Base

    for name, cls in (
        ("field_corrections", FieldCorrection),
        ("rag_chunks", RagChunk),
        ("document_classifications", DocumentClassification),
    ):
        assert name in Base.metadata.tables, f"{name} missing from Base.metadata"
        assert Base.metadata.tables[name] is cls.__table__


def test_phase3_table_columns():
    from opendoc_ai.db.session import Base

    cols = Base.metadata.tables["field_corrections"].c
    for name in (
        "id",
        "run_id",
        "workspace_id",
        "field_name",
        "old_value",
        "new_value",
        "corrected_by",
        "created_at",
    ):
        assert name in cols, f"field_corrections missing column {name}"
    assert cols["run_id"].index or any(
        ix.columns.keys() == ["run_id"]
        for ix in Base.metadata.tables["field_corrections"].indexes
    ), "field_corrections must index run_id"
    assert cols["old_value"].nullable

    cols = Base.metadata.tables["rag_chunks"].c
    for name in (
        "id",
        "workspace_id",
        "document_id",
        "run_id",
        "chunk_index",
        "text",
        "page",
        "element_ids_json",
        "vector_json",
        "created_at",
    ):
        assert name in cols, f"rag_chunks missing column {name}"
    assert any(
        ix.columns.keys() == ["workspace_id"]
        for ix in Base.metadata.tables["rag_chunks"].indexes
    ), "rag_chunks must index workspace_id"
    assert cols["run_id"].nullable
    assert cols["vector_json"].nullable
    assert cols["page"].nullable

    cols = Base.metadata.tables["document_classifications"].c
    for name in (
        "id",
        "document_id",
        "run_id",
        "doc_type",
        "confidence",
        "method",
        "evidence_json",
        "created_at",
    ):
        assert name in cols, f"document_classifications missing column {name}"
    assert cols["run_id"].nullable
    assert cols["evidence_json"].nullable


def test_ensure_schema_creates_phase3_tables(temp_db):
    ensure_schema(temp_db)

    with temp_db.connect() as conn:
        for table in PHASE3_TABLES:
            row = conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='table' AND name=:n"),
                {"n": table},
            ).fetchone()
            assert row is not None, f"ensure_schema did not create {table}"

    # Idempotent: second call must not fail.
    ensure_schema(temp_db)


def test_migration_v2_registered():
    versions = {m.version for m in MIGRATIONS}
    assert 1 in versions, "migration v1 must stay registered"
    assert 2 in versions, "migration v2 (Phase 3 tables) must be registered"


def test_ensure_schema_records_migration_v2(temp_db):
    ensure_schema(temp_db)

    assert current_version(temp_db) >= 2
    with temp_db.connect() as conn:
        row = conn.execute(
            text(
                "SELECT description FROM schema_migrations WHERE version = 2"
            )
        ).fetchone()
        assert row is not None, "migration v2 must be recorded in schema_migrations"
        assert "field_corrections" in (row[0] or "")
        assert "rag_chunks" in (row[0] or "")
        assert "document_classifications" in (row[0] or "")


def test_init_db_creates_phase3_tables(tmp_path, monkeypatch):
    """init_db() (used by app startup) must create the Phase 3 tables."""
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/init.db")

    import opendoc_ai.config as config
    import opendoc_ai.db.session as db_session

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None

    try:
        db_session.init_db()
        engine = db_session.get_engine()
        with engine.connect() as conn:
            for table in PHASE3_TABLES:
                row = conn.execute(
                    text(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table' AND name=:n"
                    ),
                    {"n": table},
                ).fetchone()
                assert row is not None, f"init_db did not create {table}"
    finally:
        config.get_settings.cache_clear()
        db_session._engine = None
        db_session._SessionLocal = None
