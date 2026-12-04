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
