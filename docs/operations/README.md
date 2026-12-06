# Operations

Operational runbooks and procedures for self-hosted OpenDoc AI. Scope: backup,
restore, disaster recovery, and post-restore consistency. Aligns with Master
Plan §20.5 (backup/restore/DR) and §24.3 (release gate: restore drill).

**Ownership:** `docs/operations/*`. User-facing backup guidance also lives in
`docs/guides/backup-restore.md`.

---

## Index

| Document | Purpose |
|---|---|
| [rpo-rto.md](rpo-rto.md) | Recommended RPO/RTO per data class (metadata / originals / derived artifacts) for self-host MVP. |
| [runbook-backup.md](runbook-backup.md) | Scheduled backups: `pg_dump` + WAL, SQLite `.backup`, object-store versioning/snapshot, quiesce-vs-reconcile. |
| [runbook-restore.md](runbook-restore.md) | Step-by-step restore of DB + object store, including re-enqueue of `queued`/`processing` runs. |
| [reconcile-storage.md](reconcile-storage.md) | Sample reconcile script: dangling keys, orphan objects, checksum mismatches. |
| [restore-drill-checklist.md](restore-drill-checklist.md) | Release-gate drill checklist (§24.3): restore within RTO, recreate a known document end-to-end. |
| [migrations.md](migrations.md) | `create_all` vs `ensure_schema` semantics, how to add tables/columns safely, recommended Alembic adoption path. |

---

## Related guides

- [`docs/guides/backup-restore.md`](../guides/backup-restore.md) — user-facing
  overview and quick reference.
- [`docs/guides/postgres.md`](../guides/postgres.md) — PostgreSQL setup,
  migrations, operational notes.
- Local `data/` tar helpers: [`scripts/backup.sh`](../../scripts/backup.sh)
  and [`scripts/restore.sh`](../../scripts/restore.sh).

## Conventions

- **Read-only scripts.** Reconcile scripts print findings; they never delete
  or mutate. Cleanup is a human-reviewed step.
- **Two-sided backups.** Database rows reference object keys. Restoring one
  side without the other creates dangling keys / orphans — always run the
  reconcile step after a restore.
- **Record numbers.** RPO/RTO must be written down per data class
  (§20.5), not "some retention". Update [rpo-rto.md](rpo-rto.md) after each
  drill with actuals.
