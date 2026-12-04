# ADR-002 — DB-backed job queue for MVP

- **Status:** Accepted
- **Date:** 2026-12-04
- **Context:** Master Plan §12.1 defines a `processing_runs` table with
  `status`, `stage`, `attempt`, `error_code`, `metrics_json`. The worker
  (`workers/worker.py`) already claims rows via `claim_next_run`, retries on
  failure up to `worker_max_attempts`, and re-queues stale `processing` runs
  older than 600s on startup. We need to decide whether this is the permanent
  queue or whether to introduce RabbitMQ/Redis/SQS now.

## Decision

1. The MVP queue **is the `processing_runs` table itself**, polled by the
   worker loop with `worker_poll_interval_seconds` (default 0.5s). No external
   broker.
2. At-least-once semantics: a crash mid-run leaves the row in `processing`;
   `requeue_stale()` promotes it back to `queued` on the next worker boot.
   After `worker_max_attempts` (default 3) the run moves to `failed` with
   `error_code = RESOURCE_LIMIT_EXCEEDED`.
3. Ordering is FIFO by `created_at` (the claim query sorts by it); priority
   can be added later as a column without breaking the contract.
4. Concurrency is limited to one worker process per DB for MVP; horizontal
   scale-out is deferred (see Alternatives).

## Consequences

- Zero extra infrastructure: SQLite is already the default
  (`OPENDOC_DATABASE_URL=sqlite:///./data/opendoc.db`).
- No broker to operate, monitor, or back up separately.
- Polling adds ~latency equal to the poll interval; acceptable for document
  processing jobs that run for seconds-to-minutes.
- Single-writer SQLite caps us at one active worker; fine for local/MVP, but
  a real multi-node deployment must swap the DB to Postgres first.

## Alternatives rejected

- **RabbitMQ / Redis Streams from day one.** Rejected for MVP: adds a
  dependency, a backup target, and a failure mode before we have any traffic.
  The `ObjectStore` / `claim_next_run` abstractions are already broker-shaped,
  so swapping in a Celery/Kombu/RQ transport later is a contained change.
- **`SELECT ... FOR UPDATE SKIP LOCKED` on SQLite.** Rejected: SQLite does
  not support row-level locks; the current optimistic claim (read-then-update
  inside a transaction) is sufficient for a single worker and honest about
  the limitation.
- **Cron-based dispatch.** Rejected: sub-second polling and retry state are
  awkward to express as cron jobs.

## Upgrade path

When traffic or deployment topology requires it, replace `claim_next_run` with
a broker consumer behind the same `ProcessingRun` lifecycle (status machine
unchanged). The worker loop, artifact writeback, and retry logic stay intact.
