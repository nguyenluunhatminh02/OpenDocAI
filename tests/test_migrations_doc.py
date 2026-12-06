"""Contract checks for docs/operations/migrations.md.

Asserts the operations migrations doc exists and covers the required topics:
- create_all semantics and limitations
- ensure_schema / MIGRATIONS / schema_migrations
- honest status (ensure_schema not called by app code)
- Alembic adoption path (recommended, not yet introduced)
- cross-links to docs/guides/postgres.md

Also asserts the ops README index and postgres.md §3 / See-also link back.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS_DOC = REPO_ROOT / "docs" / "operations" / "migrations.md"
OPS_README = REPO_ROOT / "docs" / "operations" / "README.md"
POSTGRES_GUIDE = REPO_ROOT / "docs" / "guides" / "postgres.md"


@pytest.fixture(scope="module")
def doc_text() -> str:
    assert MIGRATIONS_DOC.is_file(), f"missing {MIGRATIONS_DOC}"
    return MIGRATIONS_DOC.read_text(encoding="utf-8")


def test_migrations_doc_exists_and_is_substantial():
    assert MIGRATIONS_DOC.is_file(), f"missing {MIGRATIONS_DOC}"
    assert MIGRATIONS_DOC.stat().st_size > 1000, "migrations.md is suspiciously small"


def test_migrations_doc_mentions_create_all(doc_text: str):
    assert "create_all" in doc_text, "migrations.md must explain create_all semantics"


def test_migrations_doc_mentions_alter_limitation(doc_text: str):
    assert "cannot alter" in doc_text or "ALTER" in doc_text, (
        "migrations.md must state that create_all cannot ALTER existing schema"
    )


def test_migrations_doc_mentions_ensure_schema(doc_text: str):
    assert "ensure_schema" in doc_text, "migrations.md must document ensure_schema"


def test_migrations_doc_mentions_migrations_list(doc_text: str):
    assert "MIGRATIONS" in doc_text, "migrations.md must reference the MIGRATIONS list"


def test_migrations_doc_mentions_schema_migrations_table(doc_text: str):
    assert "schema_migrations" in doc_text, (
        "migrations.md must reference the schema_migrations tracking table"
    )


def test_migrations_doc_cross_links_postgres_guide(doc_text: str):
    assert "docs/guides/postgres.md" in doc_text, (
        "migrations.md must cross-link docs/guides/postgres.md §3"
    )


def test_migrations_doc_mentions_alembic_path(doc_text: str):
    assert "Alembic" in doc_text, (
        "migrations.md must describe the recommended Alembic adoption path"
    )


def test_migrations_doc_mentions_init_db_lifespan(doc_text: str):
    assert "init_db" in doc_text, (
        "migrations.md must mention that lifespan/API calls init_db()"
    )


def test_ops_readme_index_contains_migrations():
    text = OPS_README.read_text(encoding="utf-8")
    assert "migrations.md" in text, (
        "docs/operations/README.md index must link to migrations.md"
    )


def test_postgres_guide_links_to_migrations_doc():
    text = POSTGRES_GUIDE.read_text(encoding="utf-8")
    assert "docs/operations/migrations.md" in text, (
        "docs/guides/postgres.md must link to docs/operations/migrations.md"
    )
