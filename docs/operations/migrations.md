# Schema Migrations

Operational reference for how OpenDoc AI creates and evolves database schema,
and the recommended path to a full migration framework.

**Scope:** `create_all` semantics, safe schema evolution via `ensure_schema` /
`MIGRATIONS`, honest current status, and the Alembic adoption path.

**Related:**
- [`docs/guides/postgres.md`](../guides/postgres.md) §3 — the full how-to
  (register a `Migration`, apply to a live PG database, test on
  `OPENDOC_TEST_PG_URL`). This document does not restate it.
- Source: `python/opendoc_ai/db/session.py`, `python/opendoc_ai/db/migrations.py`
- Architecture note: `docs/architecture/overview.md` §4 (dead-code bullet).

---

## 1. `create_all` semantics (what runs today)

On startup the API lifespan and the worker both call `init_db()`:

- `python/opendoc_ai/api/app.py` — lifespan calls `init_db()`
  (see the `lifespan` function around lines 129–130).
- `python/opendoc_ai/workers/worker.py` — worker entrypoint calls `init_db()`
  (around line 392).
- `python/opendoc_ai/db/session.py` (lines 41–44) — `init_db()` imports the
  models, then runs `Base.metadata.create_all(bind=get_engine())`.

`create_all` is **create-only**. It will:

- create tables that do not yet exist (fresh databases need no manual step);
- leave existing tables untouched.

It **cannot alter** existing schema. Specifically it will never:

- `ALTER TABLE` — no add/drop/rename/retype of columns;
- rename or drop tables;
- backfill or rewrite existing row data;
- add missing indexes/constraints on tables that already exist.

So a new model class shows up automatically on the next process start, while a
changed column on an existing table does **not** — the running code and the
database silently diverge until a versioned migration is applied.

## 2. How to add schema safely

There are two mechanisms; only one is wired into the app today.

### 2.1 New tables — nothing to do

Add the model under `python/opendoc_ai/db/models.py`, register it on `Base`,
and restart. `create_all` creates the missing table on next start.

### 2.2 Everything `create_all` cannot express

For rename, retype, column add/drop, backfill, or any other change to an
**existing** table, register a versioned entry in `MIGRATIONS`
(`python/opendoc_ai/db/migrations.py`, the `MIGRATIONS` list around line 57):

```python
Migration(version=1, description="...", apply=...)
```

Each registered migration is applied **exactly once** per database by
`ensure_schema(engine)`, and the applied version is recorded in the
`schema_migrations` table (`current_version(engine)` returns the high-water
mark).

Apply it once against the target engine:

```python
from opendoc_ai.db.migrations import ensure_schema
from opendoc_ai.db.session import get_engine

ensure_schema(get_engine())
```

**The full how-to** — a worked example, applying to a live PostgreSQL
database, and running against a disposable database via `OPENDOC_TEST_PG_URL`
— lives in [`docs/guides/postgres.md`](../guides/postgres.md) §3 (the
Migrations section, lines ~120–152). Read that before writing your first
migration; this document is the operations entry point, not a duplicate.

## 3. Honest status (read this before relying on migrations)

- `MIGRATIONS` currently registers **one** entry (version 1: unique
  `workspaces.name` dedupe + `uq_workspaces_name` index; FK on
  `processing_runs.workspace_id` for new DBs only). Check the live list with
  `from opendoc_ai.db.migrations import MIGRATIONS; len(MIGRATIONS)`.
- `ensure_schema()` is **not called by application code** (API or worker). It
  is exercised by tests (`tests/test_migrations.py`) only. Startup calls
  `init_db()` → `create_all`, never `ensure_schema`.
- Consequence: until you wire `ensure_schema` into startup (or run it as an
  explicit release step), a registered `Migration` will sit unapplied no
  matter how many times the app restarts.
- `docs/architecture/overview.md` §4 already records this as dead code.

Do not assume "I added a `Migration`, so my schema change rolled out." Verify
with `current_version(engine)` against the target database.

## 4. Recommended Alembic adoption path

**Alembic is NOT introduced in this pass.** The guidance below is a
recommended future path, not current state. No Alembic dependency, config, or
`alembic/` directory exists in this repository yet.

Adopt Alembic when any of the following become routine:

- multi-column refactors or data backfills that `MIGRATIONS` would express as
  one-off imperative functions;
- more than one environment (dev / staging / prod) that must be moved through
  the same schema history independently;
- a need for autogenerate diffs against `Base.metadata`, downgrades, or a
  reviewable per-migration file history.

Suggested adoption sequence (one deliberate change, not a drive-by):

1. **Add the dependency.** `alembic` as a project dependency (decide pinning
   policy with the rest of `pyproject.toml` / lockfile — do not add it casually
   in a docs-only PR).
2. **Initialize.** `alembic init alembic` from the repository root; keep the
   generated `alembic.ini` and `alembic/` directory in version control.
3. **Wire the URL and metadata.** Point `sqlalchemy.url` at
   `get_settings().database_url` (resolve it at runtime, not by hardcoding),
   and set `target_metadata = Base.metadata` from `opendoc_ai.db.session` so
   autogenerate can diff against the ORM models.
4. **Stamp existing databases.** Databases already brought up via `create_all`
   have no Alembic history. For each such environment, create a baseline
   revision that matches the current live schema, then `alembic stamp
   <baseline>` after checking `current_version(engine)` from
   `opendoc_ai.db.migrations`. Never run `alembic upgrade head` against a
   database whose tables already exist but have no stamp — it will try to
   recreate them.
5. **Keep `ensure_schema` only as a bootstrap for fresh SQLite.** Local
   zero-config SQLite (`./data/opendoc.db`) should keep working with a single
   start-up call; do not force operators to run Alembic for a local dev file.
   PostgreSQL / multi-environment deployments move to `alembic upgrade`.
6. **Migration policy.** One migration per PR; keep migrations reversible
   (`upgrade` + `downgrade`) where the database can express it; never edit a
   migration that has been applied to a shared environment — add a new one.
7. **Test before prod.** Run migrations against a disposable PostgreSQL via
   `OPENDOC_TEST_PG_URL` (same convention as `tests/test_postgres_optional.py`)
   — point it at a throwaway database only.

When that work lands, update this document and the dead-code bullet in
`docs/architecture/overview.md` §4 in the same change.

---

## See also

- [`docs/guides/postgres.md`](../guides/postgres.md) §3 — register and apply
  `MIGRATIONS` on PostgreSQL (primary how-to).
- [`docs/operations/README.md`](README.md) — operations index.
- `python/opendoc_ai/db/migrations.py` — `MIGRATIONS`, `ensure_schema`,
  `current_version`, `schema_migrations`.
- `python/opendoc_ai/db/session.py` — `init_db()` / `create_all`.
