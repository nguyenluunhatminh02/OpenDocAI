# PostgreSQL

OpenDoc AI runs on SQLite out of the box (zero-config, single file under
`./data`). PostgreSQL is the recommended backend for anything beyond a single
local process: multiple API/worker replicas, concurrent writers, and the
`SELECT ... FOR UPDATE SKIP LOCKED` claim path in
`python/opendoc_ai/db/repository.py`.

The DB layer is dialect-agnostic SQLAlchemy 2.x. There is no PostgreSQL-only
code path: the same models, repository functions, and worker loop run against
either backend.

---

## 1. Quick start with Docker Compose

The repository ships an optional `postgres` Compose profile.

```bash
# From the repository root.
cp .env.example .env          # if you have not already

# Start Postgres (plus api/worker/web) with the profile enabled.
docker compose --profile postgres up --build
```

Then point the application at the database. In `.env`:

```dotenv
OPENDOC_DATABASE_URL=postgresql+psycopg://opendoc:changeme@db:5432/opendoc
```

`db` is the Compose service name (see `docker-compose.yml`); it is only
resolvable from inside the Compose network, which is why the API and worker
use it directly. For a host-side process talking to the published port, use
`localhost:5432` instead.

The profile defaults (override them in `.env` if you set
`POSTGRES_PASSWORD`):

| Variable | Compose default | Purpose |
|---|---|---|
| `POSTGRES_USER` | `opendoc` | Database role |
| `POSTGRES_PASSWORD` | `changeme` | Role password |
| `POSTGRES_DB` | `opendoc` | Database name |
| `POSTGRES_PORT` | `5432` | Host-published port |

> **Do not ship the default password.** `changeme` exists only so the local
> stack boots without extra setup. Set a strong `POSTGRES_PASSWORD` for any
> shared or production deployment, and keep it out of version control.

To reset the database, tear the stack down and remove the named volume:

```bash
docker compose --profile postgres down -v   # removes pgdata
```

---

## 2. Using an existing PostgreSQL server

### 2.1 Install a driver

The SQLAlchemy URL scheme selects the DBAPI. This project is documented and
tested against `psycopg` 3 (`postgresql+psycopg://`), which is **not** a base
dependency, so install it explicitly:

```bash
source .venv/bin/activate
pip install "psycopg[binary]"
```

`psycopg2` (`postgresql+psycopg2://`) also works if you prefer it, but the
examples here use psycopg 3. `asyncpg` is only for async engines and is not
used by the synchronous API/worker.

### 2.2 Set the connection URL

All settings use the `OPENDOC_` prefix (`python/opendoc_ai/config.py`):

```bash
export OPENDOC_DATABASE_URL="postgresql+psycopg://user:pass@host:5432/opendoc"
```

The URL is forwarded verbatim to `sqlalchemy.create_engine`; the SQLite-only
`check_same_thread` connect argument is added **only** for `sqlite:///` URLs.
Percent-encode special characters in the password (`@` -> `%40`, etc.), or put
the URL in `.env` rather than the shell to avoid quoting surprises.

### 2.3 Create the schema

Startup initializes the schema automatically: `python/opendoc_ai/api/app.py`
and `python/opendoc_ai/workers/worker.py` call `init_db()`, which runs
`Base.metadata.create_all`. For a fresh database no manual step is required.

To initialize explicitly (e.g. before first request, or from CI):

```python
from opendoc_ai.db.session import init_db

init_db()
```

Verify the application sees it:

```bash
source .venv/bin/activate
export PYTHONPATH=python
export OPENDOC_DATABASE_URL="postgresql+psycopg://user:pass@host:5432/opendoc"
python - <<'PY'
from opendoc_ai.db.session import get_engine
from sqlalchemy import text
with get_engine().connect() as conn:
    print(conn.execute(text("select current_database(), version()")).one())
PY
```

---

## 3. Migrations

Schema management has two mechanisms, and it is important to know which one is
active:

- **`init_db()` -> `create_all`** -- what the API and worker call today. It
  creates missing tables but **cannot alter existing ones** (no `ALTER TABLE`,
  no column changes). New tables appear automatically; changed columns do not.
- **`ensure_schema(engine)` in `python/opendoc_ai/db/migrations.py`** -- the
  versioned path. It also runs `create_all`, then applies any registered
  entries in `MIGRATIONS` once and records them in a `schema_migrations` table
  (`current_version(engine)` returns the high-water mark).

`MIGRATIONS` currently registers one entry (version 1: unique
`workspaces.name` + `uq_workspaces_name` index), so `ensure_schema` and bare
`create_all` differ on databases that still need that migration applied.
When you add a schema change that `create_all` cannot express
(rename, retype, backfill), register a `Migration(version=..., apply=...)` in
`MIGRATIONS` rather than editing tables by hand; `ensure_schema` will apply it
exactly once per database.

> Because `init_db()` does not run `MIGRATIONS`, any registered migration must
> be invoked via `ensure_schema(get_engine())` -- wire that call into startup
> or run it as a release step before rolling out code that depends on it.

Applying a migration to a live PG database:

```python
from opendoc_ai.db.migrations import current_version, ensure_schema
from opendoc_ai.db.session import get_engine

engine = get_engine()
ensure_schema(engine)
print("schema version:", current_version(engine))
```

Tested on a disposable database:

```bash
export OPENDOC_TEST_PG_URL="postgresql+psycopg://opendoc:opendoc@localhost:5432/opendoc_test"
python -m pytest tests/test_postgres_optional.py -v
```

That file's live round-trip test **drops and recreates every table** in the
database named by `OPENDOC_TEST_PG_URL`, so point it at a throwaway database
only. Without the variable the test is skipped and the offline checks still
run (engine URL forwarding + PostgreSQL DDL compilation, no server needed).

---

## 4. Operational notes

- **Connection pooling** -- SQLAlchemy's default `QueuePool` is used for
  PostgreSQL. Keep the API/worker pool small relative to `max_connections`.
  For a long-lived worker, set `pool_pre_ping=True` (not currently configured)
  so dropped connections are recycled instead of failing a job.
- **Concurrent claim** -- `claim_next_run` uses `with_for_update(skip_locked=True)`.
  On PostgreSQL this lets multiple workers claim disjoint rows; SQLite ignores
  it and relies on single-writer semantics. This is the main reason to move to
  PostgreSQL when scaling the worker.
- **Timestamps** -- models use `DateTime(timezone=True)`; PostgreSQL stores
  them as `timestamptz`. Keep the database and app hosts on UTC/NTP.
- **Data under `./data`** -- the object store (local filesystem) is still under
  `OPENDOC_DATA_DIR` unless the `s3` profile is enabled. Moving to PostgreSQL
  moves only relational state; artifact bytes stay in the object store.
- **Backups** -- `pg_dump` the database and back up the object store together;
  a restore of one without the other leaves dangling keys / missing rows.

---

## 5. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `ModuleNotFoundError: No module named 'psycopg'` / `psycopg2` | Driver not installed | `pip install "psycopg[binary]"` (matches the URL scheme) |
| `could not translate host name "db"` | Host-side process using the Compose service name | Use `localhost:5432`, or run inside Compose |
| `password authentication failed` | `.env` password differs from `POSTGRES_PASSWORD` | Keep the URL password and the role password in sync |
| `database "opendoc" does not exist` | `POSTGRES_DB` overridden, or URL names a different DB | Create the DB or correct the URL |
| Tables missing | `init_db()` never ran | Call `init_db()` / let the app start once |
| Column changes not applied | `create_all` cannot alter tables | Register a `Migration` and run `ensure_schema` |

See also: `docs/guides/quickstart.md` (general setup),
`docs/guides/api.md` (`OPENDOC_DATABASE_URL` in the configuration table),
`docs/operations/migrations.md` (operations runbook: `create_all` limits and
the recommended Alembic adoption path).
