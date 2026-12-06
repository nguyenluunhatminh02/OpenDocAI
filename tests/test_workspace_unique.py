"""Workspace.name unique constraint, ProcessingRun FK, and race-safe ensure_workspace."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from opendoc_ai.db.migrations import MIGRATIONS, current_version, ensure_schema
from opendoc_ai.db.models import ProcessingRun, Workspace


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    """Fresh SQLite DB + session caches (mirrors conftest.isolated_env)."""
    monkeypatch.setenv("OPENDOC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENDOC_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.delenv("OPENDOC_API_KEY", raising=False)

    import opendoc_ai.config as config
    import opendoc_ai.db.session as db_session

    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None
    yield tmp_path
    config.get_settings.cache_clear()
    db_session._engine = None
    db_session._SessionLocal = None


def test_workspace_name_unique(isolated_db):
    from opendoc_ai.db import get_session, init_db
    import opendoc_ai.db.session as db_session

    init_db()
    with get_session() as session:
        session.add(Workspace(name="dup"))
        session.flush()

    # Use a raw session so the expected IntegrityError does not trip
    # get_session()'s commit-on-exit (PendingRollbackError).
    db_session.get_engine()
    assert db_session._SessionLocal is not None
    session = db_session._SessionLocal()
    try:
        session.add(Workspace(name="dup"))
        with pytest.raises(IntegrityError):
            session.flush()
    finally:
        session.rollback()
        session.close()


def test_processing_run_workspace_id_has_fk():
    fks = ProcessingRun.__table__.c.workspace_id.foreign_keys
    assert len(fks) >= 1
    fk = next(iter(fks))
    assert fk.target_fullname == "workspaces.id"


def test_ensure_workspace_idempotent(isolated_db):
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.repository import ensure_workspace

    init_db()
    with get_session() as session:
        w1 = ensure_workspace(session, "default")
        w2 = ensure_workspace(session, "default")
        assert w1.id == w2.id


def test_ensure_workspace_race_returns_existing(isolated_db):
    """Lost create race: first SELECT misses the row, insert hits unique,
    ensure_workspace re-gets the existing workspace instead of raising."""
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.repository import ensure_workspace

    init_db()

    with get_session() as session:
        existing = ensure_workspace(session, "race-ws")
        existing_id = existing.id

    with get_session() as session:
        real_scalar = session.scalar
        calls = {"n": 0}

        def fake_scalar(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return None  # pretend SELECT missed the concurrent insert
            return real_scalar(*args, **kwargs)

        session.scalar = fake_scalar  # type: ignore[method-assign]
        ws = ensure_workspace(session, "race-ws")
        assert ws.id == existing_id

        # Exactly one row with this name after the lost race.
        session.scalar = real_scalar  # type: ignore[method-assign]
        count = session.execute(
            text("SELECT COUNT(*) FROM workspaces WHERE name = 'race-ws'")
        ).scalar()
        assert count == 1


def test_ensure_schema_dedupes_and_adds_unique_index():
    """Migration v1: dedupe duplicate workspace names + unique index on name."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "legacy.db"
        engine = create_engine(f"sqlite:///{db_path}", future=True)

        # Legacy table WITHOUT unique on name (pre-migration shape).
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE workspaces ("
                    "id VARCHAR(64) NOT NULL, "
                    "name VARCHAR(255) NOT NULL, "
                    "created_at DATETIME, "
                    "PRIMARY KEY (id))"
                )
            )
            conn.execute(
                text("INSERT INTO workspaces (id, name, created_at) VALUES "
                     "('ws_keep', 'dup', '2020-01-01 00:00:00'), "
                     "('ws_drop', 'dup', '2021-01-01 00:00:00')")
            )

        ensure_schema(engine)

        with engine.connect() as conn:
            rows = conn.execute(
                text("SELECT id FROM workspaces WHERE name = 'dup' ORDER BY id")
            ).fetchall()
            assert [r[0] for r in rows] == ["ws_keep"]

            idx = conn.execute(
                text(
                    "SELECT name FROM sqlite_master WHERE type = 'index' "
                    "AND name = 'uq_workspaces_name'"
                )
            ).fetchone()
            assert idx is not None

            # Second call is a no-op (migration already recorded).
            ensure_schema(engine)
            assert current_version(engine) >= 1
            rows2 = conn.execute(
                text("SELECT COUNT(*) FROM workspaces WHERE name = 'dup'")
            ).scalar()
            assert rows2 == 1

        engine.dispose()


def test_fresh_db_has_unique_index_on_workspaces_name():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "fresh.db"
        engine = create_engine(f"sqlite:///{db_path}", future=True)
        ensure_schema(engine)

        with engine.connect() as conn:
            # Either the ORM unique constraint's auto-index or our named index.
            n = conn.execute(
                text(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type = 'index' "
                    "AND tbl_name = 'workspaces' "
                    "AND (name = 'uq_workspaces_name' OR sql LIKE '%UNIQUE%')"
                )
            ).scalar()
            assert n >= 1
        engine.dispose()


def test_migrations_list_includes_version_1():
    versions = [m.version for m in MIGRATIONS]
    assert 1 in versions
