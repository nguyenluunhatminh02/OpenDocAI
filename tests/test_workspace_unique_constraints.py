"""Regression tests: unique workspaces.name, ProcessingRun FK, race-safe ensure_workspace.

These fail if the P2-workspace-unique fix is reverted:
- Workspace.name loses unique=True
- ProcessingRun.workspace_id loses ForeignKey("workspaces.id")
- ensure_workspace loses the begin_nested/IntegrityError recovery
- Migration v1 (dedupe + uq_workspaces_name) is removed
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from opendoc_ai.db.migrations import MIGRATIONS, current_version, ensure_schema
from opendoc_ai.db.models import ProcessingRun, Workspace


@pytest.fixture
def fresh_db(tmp_path, monkeypatch):
    """Isolated SQLite DB with cleared settings/engine caches."""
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


# ---------------------------------------------------------------------------
# 1. Model-level unique constraint on Workspace.name
# ---------------------------------------------------------------------------


def test_workspace_name_column_is_unique():
    col = Workspace.__table__.c.name
    assert col.unique is True, "Workspace.name must carry unique=True"


def test_duplicate_workspace_name_rejected_at_orm(fresh_db):
    """Direct ORM insert of a second row with the same name must raise."""
    from opendoc_ai.db import get_session, init_db
    import opendoc_ai.db.session as db_session

    init_db()
    with get_session() as session:
        session.add(Workspace(name="alpha"))
        session.flush()

    db_session.get_engine()
    assert db_session._SessionLocal is not None
    session = db_session._SessionLocal()
    try:
        session.add(Workspace(name="alpha"))
        with pytest.raises(IntegrityError):
            session.flush()
    finally:
        session.rollback()
        session.close()


def test_duplicate_workspace_name_rejected_at_sql_level(fresh_db):
    """Raw INSERT of a duplicate name must violate a unique index/constraint."""
    from opendoc_ai.db import init_db

    init_db()
    engine = create_engine(f"sqlite:///{fresh_db}/test.db", future=True)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO workspaces (id, name, created_at) "
                "VALUES ('ws_a', 'beta', '2020-01-01 00:00:00')"
            )
        )
        with pytest.raises(Exception) as exc:
            conn.execute(
                text(
                    "INSERT INTO workspaces (id, name, created_at) "
                    "VALUES ('ws_b', 'beta', '2020-01-02 00:00:00')"
                )
            )
        msg = str(exc.value).lower()
        assert "unique" in msg or "constraint" in msg
    engine.dispose()


def test_fresh_schema_has_unique_on_name(fresh_db):
    from opendoc_ai.db import init_db
    import opendoc_ai.db.session as db_session

    init_db()
    engine = db_session.get_engine()
    with engine.connect() as conn:
        # ORM unique=True → a UNIQUE column flag or a unique index
        # (SQLite materializes column UNIQUE as sqlite_autoindex_* with sql=NULL).
        col_unique = conn.execute(
            text(
                "SELECT \"unique\" FROM pragma_table_info('workspaces') "
                "WHERE name = 'name'"
            )
        ).scalar()
        indexes = conn.execute(
            text(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type = 'index' AND tbl_name = 'workspaces'"
            )
        ).fetchall()
        unique_index = any(
            (sql and "UNIQUE" in sql.upper()) or (name or "").startswith("uq_")
            for name, sql in indexes
        )
        assert bool(col_unique) or unique_index, (
            f"expected unique on workspaces.name, col_unique={col_unique!r}, "
            f"indexes={indexes!r}"
        )


# ---------------------------------------------------------------------------
# 2. ProcessingRun.workspace_id → workspaces.id foreign key
# ---------------------------------------------------------------------------


def test_processing_run_workspace_id_fk_target():
    fks = ProcessingRun.__table__.c.workspace_id.foreign_keys
    assert len(fks) >= 1, "ProcessingRun.workspace_id must declare a ForeignKey"
    fk = next(iter(fks))
    assert fk.target_fullname == "workspaces.id"


def test_fresh_ddl_declares_fk_on_processing_runs(fresh_db):
    """create_all DDL for new DBs must include the FK on processing_runs."""
    from opendoc_ai.db import init_db
    import opendoc_ai.db.session as db_session

    init_db()
    engine = db_session.get_engine()
    with engine.connect() as conn:
        sql = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE name = 'processing_runs'")
        ).scalar()
    assert sql is not None
    assert "FOREIGN KEY" in sql.upper()
    assert "workspaces" in sql.lower()


# ---------------------------------------------------------------------------
# 3. ensure_workspace: idempotent + race-safe via savepoint
# ---------------------------------------------------------------------------


def test_ensure_workspace_returns_same_row(fresh_db):
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.repository import ensure_workspace

    init_db()
    with get_session() as session:
        w1 = ensure_workspace(session, "shared")
        w2 = ensure_workspace(session, "shared")
        assert w1.id == w2.id
        count = session.execute(
            text("SELECT COUNT(*) FROM workspaces WHERE name = 'shared'")
        ).scalar()
        assert count == 1


def test_ensure_workspace_lost_race_recovers(fresh_db):
    """First SELECT misses a concurrent insert → IntegrityError → re-select.

    Without the begin_nested savepoint + IntegrityError handler this raises.
    """
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.repository import ensure_workspace

    init_db()

    with get_session() as session:
        winner = ensure_workspace(session, "contended")
        winner_id = winner.id

    with get_session() as session:
        real_scalar = session.scalar
        calls = {"n": 0}

        def fake_scalar(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return None  # pretend the SELECT lost the race
            return real_scalar(*args, **kwargs)

        session.scalar = fake_scalar  # type: ignore[method-assign]
        ws = ensure_workspace(session, "contended")
        session.scalar = real_scalar  # type: ignore[method-assign]

        assert ws is not None
        assert ws.id == winner_id
        n = session.execute(
            text("SELECT COUNT(*) FROM workspaces WHERE name = 'contended'")
        ).scalar()
        assert n == 1


def test_ensure_workspace_race_does_not_abort_pending_work(fresh_db):
    """Savepoint rollback must leave other uncommitted session work intact."""
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.models import Document
    from opendoc_ai.db.repository import ensure_workspace

    init_db()

    with get_session() as session:
        ensure_workspace(session, "kept-ws")

    with get_session() as session:
        # Uncommitted sibling work added before the racy ensure_workspace.
        ws = ensure_workspace(session, "kept-ws")
        pending = Document(
            workspace_id=ws.id,
            display_name="pending.pdf",
            mime_type="application/pdf",
            file_size_bytes=1,
            sha256="a" * 64,
        )
        session.add(pending)

        real_scalar = session.scalar
        calls = {"n": 0}

        def fake_scalar(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return None
            return real_scalar(*args, **kwargs)

        session.scalar = fake_scalar  # type: ignore[method-assign]
        ws2 = ensure_workspace(session, "kept-ws")
        session.scalar = real_scalar  # type: ignore[method-assign]

        assert ws2.id == ws.id
        # Pending document from before the race must still be in the session.
        assert pending in session.new or pending.id is not None
        session.flush()
        assert session.execute(
            text("SELECT COUNT(*) FROM documents WHERE display_name = 'pending.pdf'")
        ).scalar() == 1


# ---------------------------------------------------------------------------
# 4. Migration v1: dedupe duplicates + unique index + child FK repoint
# ---------------------------------------------------------------------------


def test_migration_version_1_registered():
    versions = {m.version for m in MIGRATIONS}
    assert 1 in versions, "Migration v1 (workspace name unique) must be registered"


def test_migration_dedupes_and_repoints_children():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "legacy.db"
        engine = create_engine(f"sqlite:///{db_path}", future=True)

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
                text(
                    "CREATE TABLE documents ("
                    "id VARCHAR(64) NOT NULL, "
                    "workspace_id VARCHAR(64) NOT NULL, "
                    "display_name VARCHAR(512), "
                    "PRIMARY KEY (id))"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE processing_runs ("
                    "id VARCHAR(64) NOT NULL, "
                    "workspace_id VARCHAR(64), "
                    "PRIMARY KEY (id))"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO workspaces (id, name, created_at) VALUES "
                    "('ws_keep', 'dup', '2020-01-01 00:00:00'), "
                    "('ws_drop', 'dup', '2021-01-01 00:00:00')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO documents (id, workspace_id, display_name) VALUES "
                    "('doc_old', 'ws_drop', 'from-drop'), "
                    "('doc_new', 'ws_keep', 'from-keep')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO processing_runs (id, workspace_id) VALUES "
                    "('run_old', 'ws_drop')"
                )
            )

        ensure_schema(engine)

        with engine.connect() as conn:
            # Oldest workspace kept, newer duplicate removed.
            ids = conn.execute(
                text("SELECT id FROM workspaces WHERE name = 'dup' ORDER BY id")
            ).fetchall()
            assert [r[0] for r in ids] == ["ws_keep"]

            # Child FKs repointed to the surviving workspace.
            doc_ws = dict(
                conn.execute(text("SELECT id, workspace_id FROM documents")).fetchall()
            )
            assert doc_ws["doc_old"] == "ws_keep"
            assert doc_ws["doc_new"] == "ws_keep"

            run_ws = dict(
                conn.execute(text("SELECT id, workspace_id FROM processing_runs")).fetchall()
            )
            assert run_ws["run_old"] == "ws_keep"

            # Unique index present.
            idx = conn.execute(
                text(
                    "SELECT name FROM sqlite_master WHERE type = 'index' "
                    "AND name = 'uq_workspaces_name'"
                )
            ).fetchone()
            assert idx is not None

            # Inserting a duplicate name now fails.
            with pytest.raises(Exception) as exc:
                conn.execute(
                    text(
                        "INSERT INTO workspaces (id, name, created_at) "
                        "VALUES ('ws_x', 'dup', '2022-01-01 00:00:00')"
                    )
                )
            assert "unique" in str(exc.value).lower()

        # Idempotent: second run keeps a single row and does not error.
        ensure_schema(engine)
        with engine.connect() as conn:
            assert (
                conn.execute(
                    text("SELECT COUNT(*) FROM workspaces WHERE name = 'dup'")
                ).scalar()
                == 1
            )
            assert current_version(engine) >= 1

        engine.dispose()


def test_migration_records_version_1():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "ver.db"
        engine = create_engine(f"sqlite:///{db_path}", future=True)
        ensure_schema(engine)
        with engine.connect() as conn:
            versions = {
                r[0]
                for r in conn.execute(text("SELECT version FROM schema_migrations"))
            }
        assert 1 in versions
        assert current_version(engine) >= 1
        engine.dispose()


# ---------------------------------------------------------------------------
# 5. Session note: PRAGMA foreign_keys intentionally off (documented behavior)
# ---------------------------------------------------------------------------


def test_sqlite_foreign_keys_pragma_not_enabled():
    """session.get_engine() must not enable PRAGMA foreign_keys on SQLite.

    The fix documents that existing SQLite files and synthetic workspace_id
    fixtures would break if the pragma were turned on. Guard that choice.
    """
    from opendoc_ai.config import get_settings
    import opendoc_ai.db.session as db_session

    url = get_settings().database_url
    if not url.startswith("sqlite:///"):
        pytest.skip("not a sqlite default URL")
    engine = db_session.get_engine()
    with engine.connect() as conn:
        val = conn.exec_driver_sql("PRAGMA foreign_keys").scalar()
    assert int(val or 0) == 0
