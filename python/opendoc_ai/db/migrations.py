"""Lightweight schema-initialization and versioning helper.

Provides a simple alternative to Alembic for tracking schema migrations:
- ``ensure_schema(engine)`` creates all ORM tables and applies pending migrations.
- ``current_version(engine)`` returns the highest applied migration version.
- ``MIGRATIONS`` is a list of migration dicts, each with ``version``, ``description``,
  and ``apply(engine)`` callable.

All operations are idempotent and work on SQLite.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

from sqlalchemy import Column, DateTime, Integer, String, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session


class SchemaMigrationBase(DeclarativeBase):
    """Separate Base for migration tracking table to avoid polluting ORM metadata."""

    pass


class SchemaMigration(SchemaMigrationBase):
    """Tracks applied schema migrations."""

    __tablename__ = "schema_migrations"

    version = Column(Integer, primary_key=True)
    description = Column(String(512), nullable=True)
    applied_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


MigrationApplyFn = Callable[[Engine], None]


class Migration:
    """A single schema migration."""

    def __init__(self, version: int, description: str, apply: MigrationApplyFn):
        self.version = version
        self.description = description
        self.apply = apply

    def __repr__(self) -> str:
        return f"Migration(version={self.version}, description={self.description!r})"


MIGRATIONS: list[Migration] = []


def _apply_workspace_name_unique(engine: Engine) -> None:
    """Dedupe ``workspaces`` by name (keep oldest) and add a unique index.

    Existing databases:
      * ``workspaces.name`` gains a unique index (SQLite cannot
        ``ALTER TABLE ... ADD CONSTRAINT UNIQUE``, so we create
        ``uq_workspaces_name`` instead). Fresh DBs created by ``create_all``
        already have the ORM-level unique constraint; the extra index is
        harmless and idempotent.
      * ``processing_runs.workspace_id`` → ``workspaces.id`` FK is emitted in
        DDL for databases created by ``create_all`` after this change, but is
        NOT added to existing SQLite files here (would require a risky table
        rebuild). Existing PostgreSQL databases need a manual
        ``ALTER TABLE processing_runs ADD CONSTRAINT ... FOREIGN KEY ...``.
        SQLite does not enable ``PRAGMA foreign_keys`` by default, so the FK
        is not checked on existing SQLite files either way.
    """
    with engine.begin() as conn:
        dup_names = conn.execute(
            text("SELECT name FROM workspaces GROUP BY name HAVING COUNT(*) > 1")
        ).fetchall()
        for (name,) in dup_names:
            keep = conn.execute(
                text(
                    "SELECT id FROM workspaces WHERE name = :name "
                    "ORDER BY created_at ASC, id ASC LIMIT 1"
                ),
                {"name": name},
            ).fetchone()
            if keep is None:
                continue
            keep_id = keep[0]
            others = conn.execute(
                text(
                    "SELECT id FROM workspaces WHERE name = :name AND id != :keep_id"
                ),
                {"name": name, "keep_id": keep_id},
            ).fetchall()
            for (other_id,) in others:
                # Repoint FK children before deleting the duplicate row.
                conn.execute(
                    text(
                        "UPDATE documents SET workspace_id = :keep_id "
                        "WHERE workspace_id = :other_id"
                    ),
                    {"keep_id": keep_id, "other_id": other_id},
                )
                conn.execute(
                    text(
                        "UPDATE processing_runs SET workspace_id = :keep_id "
                        "WHERE workspace_id = :other_id"
                    ),
                    {"keep_id": keep_id, "other_id": other_id},
                )
                conn.execute(
                    text("DELETE FROM workspaces WHERE id = :other_id"),
                    {"other_id": other_id},
                )
        # Unique index on name (idempotent; works for SQLite and PostgreSQL).
        conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_workspaces_name "
                "ON workspaces (name)"
            )
        )


MIGRATIONS.append(
    Migration(
        version=1,
        description=(
            "Unique workspaces.name (dedupe + uq_workspaces_name index); "
            "document ProcessingRun.workspace_id FK for new DBs only"
        ),
        apply=_apply_workspace_name_unique,
    )
)


def _create_phase3_tables(engine: Engine) -> None:
    """Create Phase 3 tables (field_corrections, rag_chunks, document_classifications).

    ``ensure_schema`` already runs ``Base.metadata.create_all()`` before applying
    migrations, so this is a belt-and-suspenders create for engines that bypass
    that path. Idempotent via ``checkfirst=True``.
    """
    from opendoc_ai.db import models  # noqa: F401  (register on Base.metadata)
    from opendoc_ai.db.session import Base

    for table in (
        models.FieldCorrection.__table__,
        models.RagChunk.__table__,
        models.DocumentClassification.__table__,
    ):
        table.create(bind=engine, checkfirst=True)


MIGRATIONS.append(
    Migration(
        version=2,
        description=(
            "Phase 3 tables: field_corrections, rag_chunks, document_classifications"
        ),
        apply=_create_phase3_tables,
    )
)


def _ensure_migration_table(engine: Engine) -> None:
    """Create the schema_migrations table if it does not exist."""
    SchemaMigrationBase.metadata.create_all(bind=engine)


def _applied_versions(engine: Engine) -> set[int]:
    """Return set of already-applied migration versions."""
    with Session(engine) as session:
        result = session.execute(text("SELECT version FROM schema_migrations"))
        return {row[0] for row in result}


def _record_migration(engine: Engine, version: int, description: str) -> None:
    """Record a migration as applied."""
    with Session(engine) as session:
        session.add(
            SchemaMigration(version=version, description=description, applied_at=_utcnow())
        )
        session.commit()


def ensure_schema(engine: Engine) -> None:
    """Initialize schema: create ORM tables and apply pending migrations.

    Idempotent: safe to call multiple times. Creates the ``schema_migrations``
    table if missing, then runs ``Base.metadata.create_all()`` for all ORM models,
    then applies any migrations in ``MIGRATIONS`` that have not yet been recorded.

    Args:
        engine: SQLAlchemy engine to operate on.
    """
    _ensure_migration_table(engine)

    # Register ORM models on Base.metadata — create_all only creates tables
    # for models already imported. init_db() does this import; ensure_schema
    # must too, otherwise a clean process (no prior models import) creates
    # nothing and migration apply then fails with "no such table".
    from opendoc_ai.db import models  # noqa: F401
    from opendoc_ai.db.session import Base

    Base.metadata.create_all(bind=engine)

    applied = _applied_versions(engine)
    for migration in sorted(MIGRATIONS, key=lambda m: m.version):
        if migration.version not in applied:
            migration.apply(engine)
            _record_migration(engine, migration.version, migration.description)


def current_version(engine: Engine) -> int:
    """Return the highest applied migration version, or 0 if none.

    Args:
        engine: SQLAlchemy engine to query.

    Returns:
        Integer version number (>= 0).
    """
    try:
        _ensure_migration_table(engine)
        with Session(engine) as session:
            result = session.execute(text("SELECT MAX(version) FROM schema_migrations"))
            row = result.scalar()
            return int(row) if row is not None else 0
    except Exception:
        return 0
