# RPO / RTO Recommendations — Self-Hosted MVP

Implements Master Plan §20.5: *"RPO/RTO cho từng loại dữ liệu … MVP self-host
có thể đặt RPO/RTO khiêm tốn, nhưng phải ghi số."*

These are **recommended starting targets** for a single-node self-hosted MVP.
Adjust after the first measured restore drill and record the rationale.

---

## Data classes

| Class | Contents | Storage | Replaceable? |
|---|---|---|---|
| **Metadata / run state** | `workspaces`, `documents`, `document_versions`, `processing_runs`, `artifacts`, `review_events` | PostgreSQL (or SQLite) | No — system of record |
| **Originals** | Uploaded source files (immutable after ingestion) | Object store, key prefix `validated/` | **No** — if lost the document can never be reprocessed |
| **Derived artifacts** | Canonical JSON, Markdown, manifest, page images | Object store, key prefix `runs/` | Partially — reprocessable from the original, but recompute cost can be high |

## Recommended targets

| Data class | RPO | RTO | Mechanism | Retention |
|---|---|---|---|---|
| Metadata (PostgreSQL, `pg_dump` only) | ≤ 24 h | ≤ 1 h | Daily `pg_dump --format=custom` | 7 daily / 4 weekly / 3 monthly |
| Metadata (PostgreSQL, + WAL archiving) | ≤ 1 h | ≤ 1 h | `pg_dump` + continuous WAL archive + daily base backup | WAL: 7 days; base: same as dump |
| Metadata (SQLite) | ≤ 24 h | ≤ 30 min | Daily `sqlite3 .backup` (quiesced) | 7 daily |
| Originals | ≤ 24 h | ≤ 1 h | rsync / volume snapshot / bucket replication | Indefinite while document row exists |
| Derived artifacts | ≤ 24 h | ≤ 2 h | Same object-store backup; lower priority than originals | 30 days past latest successful run |
| Config & secrets (`.env`, Compose) | ≤ 7 d | ≤ 30 min | Encrypted copy alongside DB backups | 4 weekly |

## Design notes

1. **Originals dominate.** Losing originals is unrecoverable; losing derived
   artifacts costs recompute time only. When backup windows are tight, back up
   originals + database first.
2. **RPO is bounded by cadence.** A daily `pg_dump` gives at best 24 h RPO.
   Add WAL archiving (§ runbook-backup.md §1.2) if that is unacceptable.
3. **RTO includes reconciliation + re-enqueue.** Budget 15–30 min after
   restore for `reconcile_storage.py` and the `processing_runs` reset before
   declaring service recovered.
4. **Queue is in the DB.** The MVP worker polls `processing_runs.status`;
   there is no external broker to back up. `queued`/`processing` runs survive
   a DB restore and are re-enqueued explicitly.
5. **SQLite deployments** have no WAL-archiving equivalent; the RPO floor is
   the copy cadence. Prefer PostgreSQL for anything beyond single-user local.

## Recording actuals

After each restore drill, record:

| Field | Value |
|---|---|
| Date | |
| Backup timestamps used (DB / objects) | |
| Dangling keys found | |
| Orphan objects found | |
| Time to full service (RTO actual) | |
| PASS / FAIL vs target | |

See [restore-drill-checklist.md](restore-drill-checklist.md).
