# ADR-006 — Queue transport: DB default with optional RabbitMQ

- **Status:** Accepted
- **Date:** 2026-12-05
- **Context:** ADR-002 chose the `processing_runs` table as the MVP queue,
  polled by the worker loop. Since then we have added a transport-agnostic
  `QueueProtocol` (`queue/base.py`) with an optional RabbitMQ (pika)
  implementation (`queue/rabbitmq.py`), envelope schema validation, and a
  `rabbitmq_url` / `rabbitmq_queue` config knob (`OPENDOC_RABBITMQ_URL`,
  `OPENDOC_RABBITMQ_QUEUE`). The worker never imports the RabbitMQ module
  eagerly — it is loaded only when the URL is configured and `pika` is
  present. We need a single decision that records the default, the escape
  hatch, and the contract the two transports must honour so the rest of the
  system (worker loop, idempotency store, retry logic, metrics) stays
  unchanged.

## Decision

1. **The DB-backed queue remains the default.** With no broker configured,
   the worker uses `claim_next_run` / `requeue_stale` against the
   `processing_runs` table exactly as ADR-002 describes. No broker is
   required to run the API, the worker, or the test suite.
2. **RabbitMQ is an opt-in alternative.** Setting `OPENDOC_RABBITMQ_URL`
   (and optionally `OPENDOC_RABBITMQ_QUEUE`, default `opendoc.jobs`) makes
   `available()` true and allows `RabbitMqQueue` to connect. The RabbitMQ
   module is import-guarded (`try / except ImportError` on `pika`); if
   `pika` is not installed the module stays importable but `available()`
   is False, and instantiating `RabbitMqQueue` raises a clear error instead
   of a stack trace from a third-party import.
3. **Both transports implement the same `QueueProtocol`.** The contract is:
   - `publish(queue, payload) -> None` — make a message visible to workers.
   - `consume(queue, handler, ...) -> None` — deliver payloads to `handler`
     until done/closed.
   - `depth(queue) -> int | None` — number of messages waiting, or `None`
     when the backend cannot report it.
   The worker loop, the idempotency store, the retry budget
   (`worker_max_attempts`), and the Prometheus counters consume this
   protocol and never branch on the transport.
4. **Envelope schema is validated on both sides.** Every message carries
   `{"run_id": str, "attempt": int, "enqueued_at": ISO8601}` and is
   rejected by the consumer if it does not match, so a misconfigured
   broker cannot silently corrupt the lifecycle.
5. **Tests must pass without RabbitMQ.** The test suite uses the DB
   transport by default; RabbitMQ-specific tests
   (`tests/test_queue_rabbitmq.py`) skip when `pika` or
   `OPENDOC_RABBITMQ_URL` is unavailable, matching the pattern established
   by `test_postgres_optional.py`.

## Consequences

- **Zero-ops default.** A fresh `docker compose up` (without the RabbitMQ
  service) runs the full pipeline. This keeps the MVP story — one binary,
  one database, one worker — intact and lets contributors work on the
  schema, API, or worker without standing up a broker.
- **Clear upgrade path.** When a deployment outgrows single-writer SQLite
  or needs multi-node fan-out, the operator installs `pika`, sets
  `OPENDOC_RABBITMQ_URL`, and points the API/worker at a shared broker.
  The worker code, the artifact writeback, the retry logic, and the
  `/metrics` counters do not change.
- **Honest failure modes.** Asking for RabbitMQ without `pika` installed
  or without a URL raises an explicit error at construction time instead
  of a vague `ModuleNotFoundError` deep in a third-party import, mirroring
  ADR-005's approach to optional engines.
- **Test surface stays small.** CI runs against the DB transport; the
  RabbitMQ path is exercised only in environments that opt in, so the
  common case stays fast and deterministic.

## Alternatives considered

- **RabbitMQ as the default.** Rejected for the same reasons ADR-002
  rejected it originally: it adds a dependency, a backup target, and a
  failure mode before we have any traffic. The DB queue is sufficient for
  document-processing jobs that run for seconds-to-minutes.
- **Redis Streams / SQS / Kombu.** Rejected for MVP: each would require
  its own adapter, its own failure-mode documentation, and its own test
  fixture. The `QueueProtocol` is deliberately narrow so that adding a
  third transport later is a contained change, but we do not ship adapters
  we are not running in production.
- **Always use the DB, no broker option.** Rejected: a real multi-node
  deployment needs a broker with proper fan-out and back-pressure. The
  RabbitMQ adapter is the escape hatch; removing it would force every
  scale-out story to rewrite the worker.
- **Celery / RQ on top of the DB.** Rejected: they would duplicate the
  `processing_runs` lifecycle (status machine, retry budget, idempotency)
  and force us to keep two sources of truth in sync. The current design
  keeps the queue and the run record in the same row.

## Upgrade path

When traffic or deployment topology requires RabbitMQ:

1. Install the optional `pika` package (`uv pip install pika`).
2. Set `OPENDOC_RABBITMQ_URL` (and optionally `OPENDOC_RABBITMQ_QUEUE`).
3. Run a RabbitMQ service reachable from both API and worker.
4. The worker loop, artifact writeback, retry logic, and metrics stay
   intact — only the transport behind `QueueProtocol` changes.

If RabbitMQ proves unreliable in production, unset `OPENDOC_RABBITMQ_URL`
(and point the DB at Postgres, per ADR-002's upgrade path) restores the
original topology without a code change.
