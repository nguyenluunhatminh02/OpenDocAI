# Restore Runbook

Step-by-step procedure to restore OpenDoc AI from backups. Covers both the
database (PostgreSQL or SQLite) and the object store. After restoring both,
you **must** re-enqueue interrupted runs and run the storage reconciliation
before declaring service recovered.

Prerequisites: backups taken per [runbook-backup.md](runbook-backup.md);
recovery objectives from [rpo-rto.md](rpo-rto.md).

---

## 0. Triage — decide what to restore

| Scenario | Restore |
|---|---|
| Database corruption / accidental drop | Database only, then reconcile |
| Object store volume loss | Object store only, then reconcile |
| Full host loss | Both, from the closest-matched backup pair |
| Single document lost | Targeted: re-upload or restore specific object |

If only one side is restored, the reconcile step (§4) will surface the skew.

---

## 1. Stop the stack

Prevent writers from mutating state mid-restore:

```bash
docker compose stop api worker web
# If using the postgres profile:
docker compose stop db
# If using the s3 profile:
docker compose stop s3
```

For a non-Docker (venv) deployment, stop the API and worker processes
manually.

---

## 2. Restore the database

### 2a. PostgreSQL from pg_dump

```bash
# Start a clean database container (or use an existing one).
docker compose --profile postgres up -d db
# Wait for readiness.
docker compose exec -T db pg_isready -U "$POSTGRES_USER"

# Drop and recreate the target database.
docker compose exec -T db psql -U "$POSTGRES_USER" -c "DROP DATABASE IF EXISTS $POSTGRES_DB;"
docker compose exec -T db psql -U "$POSTGRES_USER" -c "CREATE DATABASE $POSTGRES_DB;"

# Restore the custom-format dump.
docker compose exec -i db \
  pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists \
  < /var/backups/opendoc/postgres/opendoc_YYYYMMDDTHHMMSSZ.dump
```

Verify:

```bash
docker compose exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
  -c "SELECT count(*) FROM documents; SELECT count(*) FROM processing_runs;"
```

### 2b. PostgreSQL from base backup + WAL (PITR)

1. Stop the `db` container.
2. Replace the `pgdata` volume contents with the base backup:

   ```bash
   docker compose stop db
   docker volume rm opendocai_pgdata
   docker volume create opendocai_pgdata
   docker run --rm -v opendocai_pgdata:/var/lib/postgresql/data \
     -v /var/backups/opendoc:/backup alpine \
     sh -c "cd /var/lib/postgresql/data && tar xzf /backup/basebackup_YYYYMMDD.tar.gz"
   ```

3. Configure recovery target. Create/update `postgresql.auto.conf` inside the
   data directory:

   ```ini
   restore_command = 'cp /var/backups/opendoc/wal/%f %p'
   recovery_target_time = '2026-12-04 10:30:00 UTC'   # adjust
   recovery_target_action = 'promote'
   ```

   Mount the WAL archive volume accordingly.
4. Start the container; PostgreSQL will replay WAL up to the target:

   ```bash
   docker compose --profile postgres up -d db
   ```

5. Verify row counts as above.

### 2c. SQLite

```bash
# Stop all services first (already done in §1).
cp /var/backups/opendoc/sqlite/opendoc_YYYYMMDDTHHMMSSZ.db data/opendoc.db
```

For a `data/` tar produced by `scripts/backup.sh`, extract with
`scripts/restore.sh ARCHIVE [TARGET_DIR]` (see §3a).

Verify:

```bash
sqlite3 data/opendoc.db "SELECT count(*) FROM documents; SELECT count(*) FROM processing_runs;"
```

---

## 3. Restore the object store

### 3a. Local filesystem store (`./data/objects`)

```bash
rsync -a /var/backups/opendoc/objects_YYYYMMDD/ data/objects/
```

If the backup was taken as a single `data/` tar with `scripts/backup.sh`,
extract it instead:

```bash
scripts/restore.sh backups/opendoc_DATA_YYYYMMDDTHHMMSSZ.tar.gz ./data
# use --force only if ./data already has content you intend to overwrite
```

### 3b. SeaweedFS volume snapshot

```bash
docker volume rm opendocai_s3data
docker volume create opendocai_s3data
docker run --rm -v opendocai_s3data:/data \
  -v /var/backups/opendoc:/backup alpine \
  sh -c "cd /data && tar xzf /backup/s3data_YYYYMMDDTHHMMSSZ.tar.gz"
```

### 3c. S3-compatible (external or replicated bucket)

If you have bucket replication, point `OPENDOC_S3_ENDPOINT` and
`OPENDOC_S3_BUCKET` at the replica. If restoring from a provider-side
snapshot or versioned bucket, follow the provider's restore procedure.

---

## 4. Reconcile storage

After restoring both sides (especially if they were taken at different
times), run the reconciliation script to find dangling keys and orphan
objects:

```bash
source .venv/bin/activate
export PYTHONPATH=python
export OPENDOC_DATABASE_URL="postgresql+psycopg://opendoc:changeme@db:5432/opendoc"
# or for SQLite: export OPENDOC_DATABASE_URL="sqlite:///./data/opendoc.db"

python docs/operations/scripts/reconcile_storage.py
```

The script prints two lists:

- **Dangling keys** — DB rows referencing objects that do not exist in the
  store. For `document_versions.source_object_key` this means the original
  is lost; the document can never be reprocessed. For
  `artifacts.object_key` / `processing_runs.result_key` the derived artifact
  is missing; re-enqueue the run to regenerate it.
- **Orphan objects** — objects in the store with no referencing row. Safe to
  delete after review.

See [reconcile-storage.md](reconcile-storage.md) for the full script and
explanation.

---

## 5. Re-enqueue interrupted runs

After a restore, runs that were `processing` at backup time are stuck: the
worker that claimed them no longer exists. The worker's `requeue_stale`
hook (at startup) only re-queues runs whose `started_at` is older than 10
minutes, so recently-started runs may not be picked up automatically.

Reset them explicitly:

```sql
-- PostgreSQL (run inside the db container or via psql):
UPDATE processing_runs
SET    status = 'queued',
       started_at = NULL,
       stage = NULL
WHERE  status = 'processing';

-- Verify:
SELECT id, status, attempt FROM processing_runs WHERE status = 'queued';
```

```bash
# SQLite equivalent:
sqlite3 data/opendoc.db \
  "UPDATE processing_runs SET status='queued', started_at=NULL, stage=NULL WHERE status='processing';"
```

Runs already in `queued` need no action — the worker will claim them on its
next poll cycle.

Runs in `succeeded`, `failed`, `cancelled`, or `review_required` are
terminal and must not be touched.

> **Why not just restart the worker?** `requeue_stale` uses a 600-second
> cutoff. If the backup was taken while a run had been `processing` for
> less than 10 minutes, the stale check will not fire and the run stays
> stuck. The explicit SQL above is deterministic.

---

## 6. Restart the stack

```bash
docker compose --profile postgres --profile s3 up -d   # adjust profiles
docker compose ps                                       # verify all services
```

Watch the worker logs for the first few poll cycles:

```bash
docker compose logs -f worker
```

Confirm that re-enqueued runs transition `queued → processing → succeeded`.

---

## 7. Post-restore verification

| Check | Command / action |
|---|---|
| Health endpoint | `curl -s http://localhost:8000/healthz` → `{"status":"ok"}` |
| Document list | `curl -s http://localhost:8000/api/v1/documents -H "X-Workspace: default"` |
| Known document | Upload a test PDF, poll to `succeeded`, fetch canonical JSON |
| Artifact integrity | Spot-check `sha256` of a known original against `document_versions.sha256` |
| Re-enqueue drained | `SELECT count(*) FROM processing_runs WHERE status IN ('queued','processing');` → trending to 0 |
| Reconcile clean | Re-run `reconcile_storage.py`; dangling-key count should be 0 (or only known-unrecoverable originals) |

Record the outcome in the drill log (see
[restore-drill-checklist.md](restore-drill-checklist.md)).
