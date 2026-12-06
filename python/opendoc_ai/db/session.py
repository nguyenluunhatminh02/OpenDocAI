"""Database engine/session helpers.

SQLite by default (zero-config local); PostgreSQL via OPENDOC_DATABASE_URL.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from opendoc_ai.config import get_settings


class Base(DeclarativeBase):
    pass


_engine = None
_SessionLocal: sessionmaker[Session] | None = None


def get_engine():
    global _engine, _SessionLocal
    if _engine is None:
        url = get_settings().database_url
        if url.startswith("sqlite:///"):
            db_path = Path(url.removeprefix("sqlite:///"))
            db_path.parent.mkdir(parents=True, exist_ok=True)
            connect_args = {"check_same_thread": False}
            # Note: PRAGMA foreign_keys is intentionally NOT enabled here.
            # ProcessingRun.workspace_id has a ForeignKey in the model (enforced
            # on PostgreSQL; recorded in DDL for new SQLite DBs) but existing
            # SQLite files and synthetic workspace_id fixtures would fail if the
            # pragma were turned on without a broader data/fixture fix.
        else:
            connect_args = {}
        _engine = create_engine(url, connect_args=connect_args, future=True)
        _SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False, future=True)
    return _engine


def init_db() -> None:
    from opendoc_ai.db import models  # noqa: F401  (register models)

    Base.metadata.create_all(bind=get_engine())


@contextmanager
def get_session() -> Iterator[Session]:
    get_engine()
    assert _SessionLocal is not None
    session = _SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
