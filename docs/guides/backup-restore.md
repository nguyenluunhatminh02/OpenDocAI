# Backup & Restore

How to back up and restore OpenDoc AI. The system stores data in two places:

- **Database** (PostgreSQL or SQLite) — metadata, document registry, run
  state, artifact index.
- **Object store** (local `./data/objects`, or S3-compatible via the `s3`
  Compose profile) — original uploads (`validated/…`) and derived artifacts
  (`runs/…`).

Database rows reference object keys. Restoring one without the other leaves
**dangling keys** (row → missing object) or **orphan objects** (object → no
row). Always restore both, then reconcile.

Detailed runbooks: [`docs/operations/`](../operations/README.md).

---

## 1. RPO / RTO (recommended for self-host MVP)

| Data class | RPO | RTO | Mechanism |
|---|---|---|---|
| Metadata / run state | ≤ 24 h (≤ 1 h with WAL) | ≤ 1 h | `pg_dump` (± WAL archiving) or SQLite `.backup` |
| Originals | ≤ 24 h | ≤ 1 h | Object-store snapshot / rsync / replication |
| Derived artifacts | ≤ 24 h | ≤ 2 h | Same object-store backup; reprocessable |

Full table and rationale: [`docs/operations/rpo-rto.md`](../operations/rpo-rto.md).

---

## 2. Backing up

### PostgreSQL (`pg_dump`)

```bash
docker compose exec -T db \
  pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom --compress=6 \
  > "opendoc_$(date -u +%Y%m%dT%H%M%SZ).dump"
```

For RPO below the dump interval, enable **WAL archiving** (see
[`runbook-backup.md`](../operations/runbook-backup.md) §1.2).

### SQLite

```bash
# Quiesce writers first (stop api + worker), then:
sqlite3 data/opendoc.db ".backup '/var/backups/opendoc/opendoc_$(date -u +%Y%m%dT%H%M%SZ).db'"
```

One-shot tar of the whole `data/` tree (SQLite DB + local objects):

```bash
scripts/backup.sh [DEST_DIR]   # default DEST: ./backups
```

### Object store

```bash
# Local filesystem store:
rsync -a data/objects/ "/var/backups/opendoc/objects_$(date -u +%Y%m%d)/"

# SeaweedFS volume snapshot (quiesce `s3` first for crash consistency):
docker compose stop s3
docker run --rm -v opendocai_s3data:/data -v /var/backups/opendoc:/backup \
  alpine tar czf "/backup/s3data_$(date -u +%Y%m%dT%H%M%SZ).tar.gz" -C /data .
docker compose start s3
```

For S3-compatible stores, prefer **bucket versioning + replication** or a
provider-side snapshot. Details:
[`runbook-backup.md`](../operations/runbook-backup.md) §3.

### Quiesce vs reconcile

- **Quiesce** (stop writers, snapshot DB + objects together): simplest, no
  post-restore work. Recommended for SQLite/single-node.
- **Hot backup + reconcile**: no downtime; accept skew and fix it after
  restore with the reconcile script. Required when you cannot stop writes.

---

## 3. Restoring

High-level sequence (full steps:
[`runbook-restore.md`](../operations/runbook-restore.md)):

1. Stop the stack (`docker compose stop api worker web`).
2. Restore the database (pg_dump / PITR / SQLite copy).
3. Restore the object store (rsync / volume snapshot / replication).
   For a `data/` tar from `scripts/backup.sh`:
   `scripts/restore.sh ARCHIVE [TARGET_DIR]` (add `--force` only to
   overwrite a non-empty target).
4. Run the **reconcile script** to find dangling keys and orphans.
5. **Re-enqueue** runs stuck in `processing`:

   ```sql
   UPDATE processing_runs
   SET status = 'queued', started_at = NULL, stage = NULL
   WHERE status = 'processing';
   ```

6. Restart the stack and verify the worker drains the queue.
7. Upload a test PDF and confirm end-to-end success.

---

## 4. Reconcile after restore

```bash
PYTHONPATH=python python docs/operations/scripts/reconcile_storage.py
```

(or copy the sample script embedded in
[`docs/operations/reconcile-storage.md`](../operations/reconcile-storage.md)).
It reports:

- **Dangling keys** — rows pointing at missing objects. Originals: critical
  (document unreprocessable). Artifacts: re-enqueue the run to regenerate.
- **Orphan objects** — objects with no row. Safe to delete after review.
- **Checksum mismatches** — corruption; fall back to an earlier backup pair.

---

## 5. Restore drill (release gate)

Per Master Plan §24.3, every release must pass a restore drill: restore a
known document from backup within the RTO and reproduce its end-to-end
result. Use the checklist:
[`docs/operations/restore-drill-checklist.md`](../operations/restore-drill-checklist.md).

---

## Quick reference

| Task | Where |
|---|---|
| RPO/RTO table | [`operations/rpo-rto.md`](../operations/rpo-rto.md) |
| Backup runbook | [`operations/runbook-backup.md`](../operations/runbook-backup.md) |
| Restore runbook | [`operations/runbook-restore.md`](../operations/runbook-restore.md) |
| One-shot data/ tar | [`scripts/backup.sh`](../../scripts/backup.sh) |
| Extract data/ tar | [`scripts/restore.sh`](../../scripts/restore.sh) |
| Reconcile script | [`operations/reconcile-storage.md`](../operations/reconcile-storage.md) |
| Drill checklist | [`operations/restore-drill-checklist.md`](../operations/restore-drill-checklist.md) |
| Operations index | [`operations/README.md`](../operations/README.md) |
