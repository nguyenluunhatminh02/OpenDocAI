"""PostgreSQL support: offline config/model checks + opt-in live round-trip.

The DB layer is SQLite-by-default but is meant to run unchanged against
PostgreSQL.  ``test_postgres.md`` documents the operational side; this module
keeps the contract honest without requiring a live server.

Two layers of coverage:

1. Always-on, no network:
   - ``get_engine()`` forwards ``OPENDOC_DATABASE_URL`` verbatim and only adds
     SQLite-specific ``connect_args`` for SQLite URLs.
   - The ORM models render valid PostgreSQL DDL (``create_mock_engine`` /
     dialect compilation) with foreign keys and indexes.

2. Opt-in, live server (skipped unless ``OPENDOC_TEST_PG_URL`` is set):
   - ``init_db()`` creates the schema, then a repository round-trip exercises
     workspace -> document -> version -> run -> artifact.

Set ``OPENDOC_TEST_PG_URL`` to a *disposable* database, e.g.::

    export OPENDOC_TEST_PG_URL=postgresql+psycopg://opendoc:opendoc@localhost:5432/opendoc_test

The live test drops and recreates all tables in that database, so never point
it at data you care about.
"""

from __future__ import annotations

import importlib.util
import os
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_mock_engine

import opendoc_ai.db.session as db_session
from opendoc_ai.db import models  # noqa: F401  (register metadata)
from opendoc_ai.db.session import Base

PG_URL = "postgresql+psycopg://opendoc:opendoc@localhost:5432/opendoc_test"


@pytest.fixture()
def isolated_db_env(monkeypatch):
    """Point settings at PG_URL and reset the module-level engine cache.

    Restores the previous engine/settings on teardown so other tests keep
    using their own SQLite databases.
    """

    import opendoc_ai.config as config

    monkeypatch.setenv("OPENDOC_DATABASE_URL", PG_URL)
    config.get_settings.cache_clear()

    previous_engine = db_session._engine
    previous_session = db_session._SessionLocal
    db_session._engine = None
    db_session._SessionLocal = None

    try:
        yield config
    finally:
        db_session._engine = previous_engine
        db_session._SessionLocal = previous_session
        config.get_settings.cache_clear()


# --------------------------------------------------------------------------- #
# 1a. Engine URL must be forwarded untouched for PostgreSQL.
# --------------------------------------------------------------------------- #
def test_create_engine_uses_postgres_url_verbatim(isolated_db_env):
    sentinel = MagicMock(name="engine")
    with patch.object(db_session, "create_engine", return_value=sentinel) as fake:
        engine = db_session.get_engine()

    assert engine is sentinel
    fake.assert_called_once()
    _args, kwargs = fake.call_args
    assert _args[0] == PG_URL
    # SQLite's check_same_thread must NOT leak into a PostgreSQL connection.
    assert kwargs["connect_args"] == {}
    assert kwargs["future"] is True


def test_session_factory_bound_to_postgres_engine(isolated_db_env):
    with patch.object(db_session, "create_engine", return_value=MagicMock()):
        db_session.get_engine()

    assert db_session._SessionLocal is not None
    # The sessionmaker must be bound to the engine get_engine produced.
    assert db_session._SessionLocal.kw["bind"] is db_session._engine


# --------------------------------------------------------------------------- #
# 1b. Models must compile to PostgreSQL DDL (no server, no driver needed).
# --------------------------------------------------------------------------- #
def test_models_compile_to_postgresql_ddl():
    collected: list[str] = []

    def _executor(sql, *args, **kwargs):  # pragma: no cover - exercised once
        collected.append(str(sql.compile(dialect=engine.dialect)))

    engine = create_mock_engine("postgresql+psycopg://u:p@localhost:5432/db", _executor)
    Base.metadata.create_all(engine, checkfirst=False)

    ddl = "\n".join(collected)
    expected_tables = {
        "workspaces",
        "documents",
        "document_versions",
        "processing_runs",
        "artifacts",
        "review_events",
    }
    for table in expected_tables:
        assert f"CREATE TABLE {table} (" in ddl, f"missing DDL for {table}"

    # PostgreSQL rendering: no SQLite-isms, and VARCHAR/foreign keys present.
    assert "AUTOINCREMENT" not in ddl.upper()
    assert "FOREIGN KEY" in ddl.upper()
    assert "VARCHAR(64)" in ddl

    # Indexes declared with index=True must actually be emitted.
    assert "CREATE INDEX" in ddl.upper()


def test_postgres_dialect_accepts_uuid_and_timestamp_columns():
    """Column types used by the models must be portable to PostgreSQL."""
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateTable

    dialect = postgresql.dialect()
    for table in Base.metadata.sorted_tables:
        # Compiling every table under the PostgreSQL dialect is the contract;
        # a TypeError here would mean a non-portable column type slipped in.
        rendered = str(CreateTable(table).compile(dialect=dialect))
        assert table.name in rendered


# --------------------------------------------------------------------------- #
# 2. Opt-in live round-trip (skipped without a reachable PG + driver).
# --------------------------------------------------------------------------- #
def _pg_driver_available(url: str) -> bool:
    """Return True when the DBAPI named by *url* can be imported."""
    if url.startswith("postgresql+psycopg2"):
        module = "psycopg2"
    elif url.startswith("postgresql+psycopg"):
        module = "psycopg"
    elif url.startswith("postgresql+asyncpg"):
        module = "asyncpg"
    else:
        # Plain postgresql:// defaults to psycopg2.
        module = "psycopg2"
    return importlib.util.find_spec(module) is not None


@pytest.mark.skipif(
    not os.environ.get("OPENDOC_TEST_PG_URL"),
    reason="set OPENDOC_TEST_PG_URL to a disposable PostgreSQL database to run",
)
def test_init_db_and_repository_roundtrip(monkeypatch):
    url = os.environ["OPENDOC_TEST_PG_URL"]
    if not _pg_driver_available(url):
        pytest.skip(f"PostgreSQL driver for {url!r} is not installed")

    import opendoc_ai.config as config
    from opendoc_ai.db.repository import (
        add_artifact,
        artifacts_for_run,
        claim_next_run,
        ensure_workspace,
        get_document,
        get_run,
        latest_version,
        list_documents,
        list_runs,
    )
    from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun

    monkeypatch.setenv("OPENDOC_DATABASE_URL", url)
    config.get_settings.cache_clear()

    previous_engine = db_session._engine
    previous_session = db_session._SessionLocal
    db_session._engine = None
    db_session._SessionLocal = None

    try:
        # This database is disposable: start from a clean slate.
        Base.metadata.drop_all(bind=db_session.get_engine())
        db_session.init_db()

        with db_session.get_session() as session:
            ws = ensure_workspace(session, name="pg-roundtrip")
            session.flush()

            doc = Document(
                workspace_id=ws.id,
                display_name="pg.pdf",
                mime_type="application/pdf",
                file_size_bytes=42,
                sha256="0" * 64,
                status="queued",
            )
            session.add(doc)
            session.flush()

            version = DocumentVersion(
                document_id=doc.id,
                version_number=1,
                source_object_key=f"validated/{ws.id}/{doc.id}/pg.pdf",
                sha256="0" * 64,
                page_count=1,
            )
            session.add(version)
            session.flush()

            run = ProcessingRun(
                document_version_id=version.id,
                workspace_id=ws.id,
                pipeline_profile="balanced-v1",
                engine_name="native-pdf",
                engine_version="0.1.0",
                status="queued",
            )
            session.add(run)
            session.flush()
            session.commit()

            doc_id, run_id, ws_id = doc.id, run.id, ws.id

        # Read paths: every query is workspace-scoped.
        with db_session.get_session() as session:
            assert get_document(session, doc_id, ws_id) is not None
            assert get_document(session, doc_id, "ws_other") is None
            assert any(d.id == doc_id for d in list_documents(session, ws_id))
            assert latest_version(session, doc_id).id == version.id
            assert get_run(session, run_id, ws_id) is not None
            assert [r.id for r in list_runs(session, doc_id, ws_id)] == [run_id]

        # Claim (uses SELECT ... FOR UPDATE SKIP LOCKED on PostgreSQL).
        with db_session.get_session() as session:
            claimed = claim_next_run(session)
            assert claimed is not None and claimed.id == run_id
            assert claimed.status == "processing"
            assert claimed.attempt == 1

        # Artifact write + read round-trip.
        with db_session.get_session() as session:
            add_artifact(
                session,
                run_id,
                artifact_type="canonical_document",
                object_key=f"runs/{run_id}/result.json",
                mime_type="application/json",
                size_bytes=2,
            )
            session.flush()  # Ensure artifact is visible to the query below.
            arts = artifacts_for_run(session, run_id)
            assert len(arts) == 1
            assert arts[0].artifact_type == "canonical_document"
    finally:
        try:
            Base.metadata.drop_all(bind=db_session.get_engine())
        finally:
            db_session._engine = previous_engine
            db_session._SessionLocal = previous_session
            config.get_settings.cache_clear()
