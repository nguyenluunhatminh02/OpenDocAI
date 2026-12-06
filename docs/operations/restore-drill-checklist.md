# Restore Drill Checklist

Release gate per Master Plan §24.3:

> **Restore drill** từ backup đã chạy thành công trong RTO (§20.5) và tái
> tạo được một tài liệu mẫu end-to-end.

Run this before every release tag. Time the drill — that number is your
actual RTO. Target: within the RTO in [rpo-rto.md](rpo-rto.md).

---

## Preparation

- [ ] Pick a **known sample document** (fixture or uploaded test PDF) whose
      canonical JSON you already have a copy of (or can regenerate once).
- [ ] Record its `document_id`, `processing_run_id`, and `sha256`.
- [ ] Choose the backup pair to restore (DB dump + object snapshot) and
      record both **timestamps**.
- [ ] SQLite/local-store MVP path: take the backup with
      `scripts/backup.sh` (or a scheduled run from
      [runbook-backup.md](runbook-backup.md)) and restore with
      `scripts/restore.sh`.
- [ ] Use an **isolated environment** (fresh Compose project, or restore
      over a dev instance — never production without a rollback plan).
- [ ] Start a timer.

## Restore

- [ ] Stop the stack (`docker compose stop api worker web`).
- [ ] Restore the database (§2a/2b/2c of [runbook-restore.md](runbook-restore.md)).
- [ ] Restore the object store (§3).
- [ ] Verify row counts in the DB.
- [ ] Run `reconcile_storage.py`
      ([reconcile-storage.md](reconcile-storage.md)) — record dangling-key
      and orphan-object counts.
- [ ] Re-enqueue `processing` runs (§5 of the runbook) — record how many were
      reset.
- [ ] Start the stack and confirm the worker picks up re-enqueued runs.

## End-to-end verification

- [ ] `GET /healthz` returns `{"status":"ok"}`.
- [ ] The known document appears in the document list.
- [ ] Its original object exists and `sha256` matches
      `document_versions.sha256`.
- [ ] Fetch `GET /api/v1/runs/{runId}/result` — canonical JSON loads.
- [ ] Upload a **fresh** test PDF → reaches `succeeded` within normal time.
- [ ] Export (Markdown) works for the known document.

## Reconcile & cleanup

- [ ] Re-run `reconcile_storage.py` — dangling keys = 0 (or only
      documented-unrecoverable originals).
- [ ] Review orphans; delete only after review.
- [ ] No runs stuck in `queued`/`processing` longer than expected.

## Record

| Field | Value |
|---|---|
| Date / drill # | |
| Backup pair timestamps (DB / objects) | |
| Dangling keys (before → after) | |
| Orphan objects (before → after) | |
| Runs re-enqueued | |
| Time to full service | |
| PASS/FAIL vs RTO target | |
| Notes / surprises | |

## Sign-off

- [ ] Actual RTO recorded and within target (or target revised with
      rationale in [rpo-rto.md](rpo-rto.md)).
- [ ] Update this file if any step was wrong or missing.
