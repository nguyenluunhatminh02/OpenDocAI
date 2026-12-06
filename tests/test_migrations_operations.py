"""Contract tests for the P2-migrations operations docs fix.

The fix added ``docs/operations/migrations.md`` as the operations entry point
for schema evolution and cross-linked it from:

- ``docs/operations/README.md`` (index row),
- ``docs/guides/postgres.md`` (See-also),
- ``docs/architecture/overview.md`` (§4 dead-code bullet).

These checks FAIL if any of those artifacts are reverted, and additionally pin
the doc's honesty against the actual code (``create_all`` only in startup,
``ensure_schema`` not wired into app/worker, Alembic not introduced).

Complements ``tests/test_migrations_doc.py`` (topic substring checks) with
section structure, link integrity, index ordering, and code-anchored honesty.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

MIGRATIONS_DOC = REPO_ROOT / "docs" / "operations" / "migrations.md"
OPS_README = REPO_ROOT / "docs" / "operations" / "README.md"
POSTGRES_GUIDE = REPO_ROOT / "docs" / "guides" / "postgres.md"
OVERVIEW_MD = REPO_ROOT / "docs" / "architecture" / "overview.md"

APP_PY = REPO_ROOT / "python" / "opendoc_ai" / "api" / "app.py"
WORKER_PY = REPO_ROOT / "python" / "opendoc_ai" / "workers" / "worker.py"
SESSION_PY = REPO_ROOT / "python" / "opendoc_ai" / "db" / "session.py"
MIGRATIONS_PY = REPO_ROOT / "python" / "opendoc_ai" / "db" / "migrations.py"
PYPROJECT = REPO_ROOT / "pyproject.toml"


def _read(path: Path) -> str:
    assert path.is_file(), f"missing required file: {path}"
    return path.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def doc_text() -> str:
    return _read(MIGRATIONS_DOC)


# ---------------------------------------------------------------------------
# (1) The entry-point doc exists and is a real operations document.
# ---------------------------------------------------------------------------


def test_migrations_doc_exists_and_is_substantial():
    assert MIGRATIONS_DOC.is_file(), (
        "docs/operations/migrations.md is missing (fix reverted?)"
    )
    size = MIGRATIONS_DOC.stat().st_size
    assert size > 3000, f"migrations.md too small to be the ops entry point ({size}B)"


def test_migrations_doc_section_structure(doc_text: str):
    """The doc must keep its four top-level sections, not a stub."""
    required_headings = [
        "## 1.",
        "## 2.",
        "## 3.",
        "## 4.",
    ]
    for heading in required_headings:
        assert heading in doc_text, f"migrations.md missing section heading {heading!r}"
    # Named sections from the fix.
    assert "create_all" in doc_text
    assert "How to add" in doc_text
    assert "Honest status" in doc_text
    assert "Alembic" in doc_text


def test_migrations_doc_core_concepts(doc_text: str):
    for concept in (
        "create_all",
        "ensure_schema",
        "MIGRATIONS",
        "schema_migrations",
        "init_db",
        "current_version",
        "Migration(version=",
    ):
        assert concept in doc_text, f"migrations.md must mention {concept!r}"
    assert "cannot alter" in doc_text or "ALTER" in doc_text, (
        "migrations.md must state create_all cannot ALTER existing schema"
    )


def test_migrations_doc_alembic_is_recommended_not_introduced(doc_text: str):
    assert "Alembic" in doc_text
    assert "NOT introduced" in doc_text, (
        "migrations.md must say Alembic is NOT introduced in this pass"
    )
    # Code anchors: no Alembic actually present in the repo.
    assert not (REPO_ROOT / "alembic").exists(), "alembic/ dir exists but doc says not introduced"
    assert "alembic" not in _read(PYPROJECT).lower(), (
        "alembic declared in pyproject but doc says not introduced"
    )


# ---------------------------------------------------------------------------
# (2) Cross-links from the three updated docs.
# ---------------------------------------------------------------------------


def test_ops_readme_index_links_migrations():
    text = _read(OPS_README)
    row = "| [migrations.md](migrations.md) |"
    assert row in text, (
        "docs/operations/README.md index must contain a table row linking migrations.md"
    )


def test_ops_readme_index_orders_migrations_after_restore_drill():
    text = _read(OPS_README)
    drill_idx = text.find("restore-drill-checklist.md")
    migrations_idx = text.find("[migrations.md](migrations.md)")
    assert drill_idx != -1 and migrations_idx != -1, "index rows missing"
    assert migrations_idx > drill_idx, (
        "migrations.md index row should appear after restore-drill-checklist"
    )


def test_postgres_guide_see_also_links_migrations_doc():
    text = _read(POSTGRES_GUIDE)
    assert "docs/operations/migrations.md" in text, (
        "docs/guides/postgres.md See-also must link docs/operations/migrations.md"
    )


def test_overview_dead_code_bullet_links_migrations_doc():
    text = _read(OVERVIEW_MD)
    assert "docs/operations/migrations.md" in text, (
        "docs/architecture/overview.md §4 must reference docs/operations/migrations.md"
    )
    # The bullet must still admit init_db -> create_all only (honest, not claimed wired).
    assert "create_all" in text, "overview must keep the create_all admission"
    assert "ensure_schema" in text, "overview §4 bullet must name ensure_schema"


def test_migrations_doc_links_back_to_postgres_and_ops_index(doc_text: str):
    assert "docs/guides/postgres.md" in doc_text, (
        "migrations.md must cross-link docs/guides/postgres.md §3"
    )
    assert "README.md" in doc_text, "migrations.md must link the ops index"


def test_migrations_doc_relative_links_resolve(doc_text: str):
    """Every relative markdown link in migrations.md must point at a real file."""
    base = MIGRATIONS_DOC.parent
    links = re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", doc_text)
    assert links, "expected at least one relative link in migrations.md"
    for href in links:
        if href.startswith(("http://", "https://", "mailto:")):
            continue
        target = (base / href).resolve()
        assert target.exists(), f"broken relative link in migrations.md: {href}"


# ---------------------------------------------------------------------------
# (3) Doc honesty against the actual code (anchors that must stay true).
# ---------------------------------------------------------------------------


def test_startup_calls_init_db_not_ensure_schema():
    app_src = _read(APP_PY)
    worker_src = _read(WORKER_PY)
    assert "init_db()" in app_src, "API lifespan must call init_db()"
    assert "init_db()" in worker_src, "worker entrypoint must call init_db()"
    for name, src in (("app.py", app_src), ("worker.py", worker_src)):
        assert "ensure_schema" not in src, (
            f"{name} now calls ensure_schema — update migrations.md §3 honest status"
        )


def test_init_db_still_uses_create_all_only():
    src = _read(SESSION_PY)
    # Extract the init_db function body (up to next top-level def).
    match = re.search(r"def init_db\(\).*?(?=\ndef |\Z)", src, re.S)
    assert match, "init_db not found in session.py"
    body = match.group(0)
    assert "create_all" in body, "init_db must run Base.metadata.create_all"
    assert "ensure_schema" not in body, (
        "init_db now calls ensure_schema — update migrations.md §3 honest status"
    )


def test_migrations_module_exposes_documented_api():
    src = _read(MIGRATIONS_PY)
    for symbol in ("def ensure_schema", "def current_version", "MIGRATIONS", "schema_migrations"):
        assert symbol in src, f"migrations.py must define/document {symbol!r}"


def test_doc_honest_status_matches_code(doc_text: str):
    """§3 must warn that ensure_schema is not called by application code."""
    assert "not called by application code" in doc_text, (
        "migrations.md §3 must state ensure_schema is not called by application code"
    )
    # Cross-check that the claim is still true right now.
    assert "ensure_schema" not in _read(APP_PY)
    assert "ensure_schema" not in _read(WORKER_PY)


def test_doc_keeps_alembic_as_future_recommendation(doc_text: str):
    """The Alembic section must stay framed as a future path, not current state."""
    assert "NOT introduced" in doc_text, (
        "migrations.md must say Alembic is NOT introduced in this pass"
    )
    assert "recommended future path" in doc_text or "Adopt Alembic when" in doc_text, (
        "migrations.md §4 must frame Alembic as a future adoption path"
    )
    # No claim that `alembic upgrade` is the current release procedure.
    lower = doc_text.lower()
    assert "release step: alembic upgrade" not in lower
    assert "run alembic upgrade" not in lower or "never run" in lower
