# Backup Runbook

Covers scheduled backups for both halves of OpenDoc AI state: the database
(PostgreSQL or SQLite) and the object store. Follow
[rpo-rto.md](rpo-rto.md) for cadence/retention targets. Restore procedure:
[runbook-restore.md](runbook-restore.md).

Assumptions: commands run from the repository root; the stack is the Docker
Compose setup in `docker-compose.yml` (`api`, `worker`, optional `db`
PostgreSQL profile, optional `s3` SeaweedFS profile), or a plain venv run
with SQLite + the local object store under `./data`.

---

## 1. PostgreSQL: pg_dump + WAL

### 1.1 Logical backup with pg_dump (baseline, always do this)

`pg_dump` is the portable, version-resilient baseline. Schedule it (cron,
systemd timer, or host scheduler) at the cadence required by your metadata
RPO. Example — daily at 02:00:

```bash
#!/usr/bin/env bash
# /etc/cron.d/opendoc-pgdump equivalent; adjust credentials/source.
set -euo pipefail

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
DEST=/var/backups/opendoc/postgres
mkdir -p "$DEST"

# Use the published port (POSTGRES_PORT, default 5432) or exec inside compose.
docker compose exec -T db \
  pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
    --format=custom --compress=6 \
  > "$DEST/opendoc_${STAMP}.dump"

# Retention: keep 7 daily, 4 weekly, 3 monthly (adjust to policy).
find "$DEST" -name 'opendoc_*.dump' -mtime +7 -delete
```

Notes:

- `--format=custom` produces a restorable archive (`pg_restore -d`). Keep at
  least one dump verified by an actual restore drill, not just a successful
  dump exit code.
- Never embed the database password in this script; use `~/.pgpass`, a
  `PGPASSWORD` from a protected env file, or peer auth inside the container.
- Back up `.env` and Compose overrides together with the dump (see §4).

### 1.2 WAL archiving / PITR (optional, for RPO below one dump interval)

A dump only gets you to dump time. If a crash at 14:00 with a 02:00 dump is
unacceptable, add WAL archiving so you can recover to any point in time:

1. In the PostgreSQL container/server configuration:

   ```ini
   # postgresql.conf
   wal_level = replica
   archive_mode = on
   archive_command = 'test ! -f /var/backups/opendoc/wal/%f && cp %p /var/backups/opendoc/wal/%f'
   ```

   Mount a durable volume at `/var/backups/opendoc/wal` (not inside the
   `pgdata` volume).
2. Take a **base backup** daily (this replaces nothing — it anchors the WAL
   chain):

   ```bash
   docker compose exec -T db \
     pg_basebackup -U "$POSTGRES_USER" -D - -Ft -z \
     > "/var/backups/opendoc/basebackup_$(date -u +%Y%m%d).tar.gz"
   ```
3. Restore path: base backup + `recovery_target_time` + replayed WAL. Test
   it in a drill; PITR configuration errors are only discovered when you
   need them.

Keep the `pg_dump` schedule even with WAL archiving — dumps are your
cross-version and corruption-escape hatch.

---

## 2. SQLite backup (default MVP backend)

SQLite has no WAL-archiving story here; back up the database file with writes
quiesced. For a one-shot tar of the whole `data/` tree (SQLite DB +
`objects/`), use [`scripts/backup.sh`](../../scripts/backup.sh).

```bash
# Stop writers first (see §5 quiesce), then:
cp data/opendoc.db "/var/backups/opendoc/sqlite/opendoc_$(date -u +%Y%m%dT%H%M%SZ).db"
```

If downtime is not acceptable, use SQLite's online backup API instead of a
raw copy:

```bash
sqlite3 data/opendoc.db ".backup '/var/backups/opendoc/sqlite/opendoc_$(date -u +%Y%m%dT%H%M%SZ).db'"
```

---

## 3. Object store: versioning, replication, snapshots

The object store holds originals (`validated/...`) and derived artifacts
(`runs/...`). Back it up on the same cadence as the database so the pair can
be restored together.

### 3.1 Local filesystem store (`./data/objects`)

```bash
rsync -a --delete data/objects/ "/var/backups/opendoc/objects_$(date -u +%Y%m%d)/"
# or a filesystem snapshot if the volume supports it:
#   btrfs subvolume snapshot / zfs snapshot / lvm snapshot
# One-shot tar of data/ (DB + objects): scripts/backup.sh
```

- `rsync` gives point-in-time copies; pair each with a same-minute database
  dump.
- Verify checksums occasionally: originals carry `sha256` in
  `documents`/`document_versions`; spot-check with `sha256sum`.

### 3.2 S3-compatible store (SeaweedFS `s3` profile or external)

Choose one or combine:

| Mechanism | How | Trade-off |
|---|---|---|
| **Versioning** | Enable bucket versioning (S3 API `PUT /?versioning`). Deleted/overwritten keys keep prior versions. | Protects against accidental delete/overwrite, not full-bucket loss. |
| **Replication** | Replicate the bucket to a second bucket/endpoint (SeaweedFS filer replication, or provider-side replication). | Protects against node/volume loss. |
| **Volume snapshot** | Snapshot the `s3data` Compose volume (or SeaweedFS `-dir` volume) with writes quiesced. | Simple for self-host; crash-consistent unless quiesced. |

Self-hosted MVP recommendation: **versioning on + weekly volume snapshot**,
with an off-site copy of the snapshot if originals are irreplaceable.

```bash
# Snapshot the SeaweedFS volume (quiesce first if crash-consistency matters):
docker compose stop s3
docker run --rm -v opendocai_s3data:/data -v /var/backups/opendoc:/backup alpine \
  tar czf "/backup/s3data_$(date -u +%Y%m%dT%H%M%SZ).tar.gz" -C /data .
docker compose start s3
```

---

## 4. Configuration and secrets

Back up alongside the database dump:

- `.env` (contains `OPENDOC_*` settings and any S3 credentials)
- `docker-compose.yml` overrides
- any reverse-proxy/TLS configuration

Store these **separately and with tighter access control** than dump files;
they contain credentials.

---

## 5. Consistency: quiesce vs reconcile

Because DB rows reference object keys, a backup taken while both systems
accept writes can skew. Master Plan §20.5 allows two strategies — pick one
per deployment and document it:

### Strategy A — Quiesce during snapshot (simplest, short outage)

1. Stop writers: `docker compose stop api worker` (SQLite) or stop `api`
   and `worker` only (PostgreSQL keeps running; just stop app writes).
   `scripts/backup.sh` performs this best-effort quiesce automatically when
   Docker Compose is available (skip with `OPENDOC_QUIESCE=0`).
2. Take the database backup (§1 or §2) and the object store backup (§3)
   back-to-back.
3. Restart: `docker compose start api worker`.

Result: both backups reflect the same instant; no reconciliation needed on
restore. Acceptable when a minute or two of monthly/weekly downtime is fine.

### Strategy B — Hot backup + post-restore reconcile (no outage)

1. Take database and object store backups independently while the system runs.
2. Accept that restore may show skew: rows added after the older side was
   captured (dangling keys) or objects written after the DB backup (orphans).
3. After any restore, run
   [scripts/reconcile_storage.py](scripts/reconcile_storage.py) and follow
   [runbook-restore.md](runbook-restore.md) to fix skew.

MVP recommendation: **Strategy A** for SQLite deployments; **Strategy B**
(with reconciliation) once the PostgreSQL profile is in use and uptime
matters.

---

## 6. Verification

A backup that has never been restored is a hope, not a backup.

- After each backup cycle, confirm file presence and non-zero size.
- Weekly: `pg_restore --list` (or `sqlite3 ... .tables`) against a scratch
  database to prove the dump loads.
- Per release: a full restore drill — see
  [restore-drill-checklist.md](restore-drill-checklist.md). The drill uses
  `scripts/restore.sh` to extract a `data/` tar produced by
  `scripts/backup.sh` (MVP SQLite/local-store path).
