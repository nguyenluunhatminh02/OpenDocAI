# Events, Envelope, and Idempotency

Code-grounded view of OpenDoc AI's message contract. Measured against Master
Plan §9.4 (`OpenDoc_AI_Master_Plan.md`) and the modules under
`python/opendoc_ai/`. Read alongside `docs/architecture/overview.md`,
`docs/decisions/ADR-002-worker-queue-db.md`, and `docs/guides/api.md`.

---

## 1. Unit of work: `processing_run_id`

The whole system uses **one** job identifier: `processing_run_id`. There is no
separate `job_id`. If UI/API copy says "job", it is an alias of
`processing_run_id`.

- `document_id` + `document_version_id` identify **which input**.
- `processing_run_id` identifies **one processing pass** of that input under a
  specific config.
- Reprocess creates a **new** `processing_run_id`; it never overwrites an old
  run.

Real columns: `python/opendoc_ai/db/models.py` (`ProcessingRun.id`), claimed by
`claim_next_run` in `python/opendoc_ai/db/repository.py`.

---

## 2. Envelope (API → worker) — Master Plan §9.4

Every queue payload is a JSON object whose form follows the §9.4 envelope.
Required fields are enforced by `ENVELOPE_REQUIRED_FIELDS` /
`validate_envelope` in `python/opendoc_ai/queue/base.py`:

- `event_id`
- `event_type`
- `schema_version` (string `"1.0"`, never an int)
- `processing_run_id`

Helpers: `build_envelope(...)` generates `event_id` / `created_at` and defaults
`idempotency_key` to `processing_run_id`.

### Example (from the plan)

```json
{
  "event_id": "evt_01",
  "event_type": "document.process.requested",
  "schema_version": "1.0",
  "processing_run_id": "run_01",
  "workspace_id": "ws_01",
  "document_id": "doc_01",
  "document_version_id": "dv_01",
  "source_object_key": "ws_01/doc_01/dv_01/source.pdf",
  "pipeline_profile": "balanced-v1",
  "pipeline_version": "balanced-2026.12",
  "config_hash": "sha256:...",
  "attempt": 1,
  "max_attempts": 3,
  "deadline_at": "2026-12-03T10:10:00Z",
  "idempotency_key": "run_01",
  "traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
  "correlation_id": "req_01",
  "created_at": "2026-12-03T10:00:00Z"
}
```

Conventions:

- `schema_version` is a **string** (`"1.0"`), aligned with the canonical
  document schema (ADR-004, `python/opendoc_ai/schemas/document.py`).
- `workspace_id` is the only technical tenant field in envelope / DB / API.
  Do not use `tenant_id` on the wire.
- `source_object_key` must live under the `validated/` prefix; the worker
  refuses objects outside it.
- `idempotency_key` defaults to `processing_run_id`; consumers **upsert** by
  this key, never append duplicates.
- Never put binary document bytes on the queue — references and metadata only.

---

## 3. Worker → API events (three required)

Messages must be **persistent** and publish through exchange `opendoc.jobs`
with the matching routing key. The API consumer upserts by
`processing_run_id`.

| `event_type` | Routing key | Required payload |
|---|---|---|
| `document.process.progress` | `job.progress` | `processing_run_id`, `stage` (`routing`/`ocr`/`layout`/`table`/`export`), `completed_pages`, `total_pages`, `attempt`, `updated_at` |
| `document.process.succeeded` | `job.succeeded` | `processing_run_id`, `artifact_keys` (`canonical_document`, `markdown`, `manifest`), `warnings[]`, `metrics_json` (`duration_ms`, `pages`, `peak_ram_mb`), `quality_status` (`succeeded`/`review_required`), `completed_at` |
| `document.process.failed` | `job.failed` | `processing_run_id`, `error_code` (§19.4), `error_message_safe`, `attempt`, `retryable` (bool), `failed_at` |

Rules:

- `succeeded` is the **only** source of result object keys; the API must not
  guess `runs/{run_id}/...` keys.
- `failed` with `retryable=false` → run goes straight to `failed`.
- `failed` with `retryable=true` and `attempt < max_attempts` →
  `queued` (retry); exhausted attempts → dead-letter / `failed`.

### Status today (honest)

- Envelope construction and validation live in
  `python/opendoc_ai/queue/base.py` (used by `tests/test_queue_rabbitmq.py`).
- `python/opendoc_ai/queue/rabbitmq.py` can publish/consume these envelopes
  when `pika` + `OPENDOC_RABBITMQ_URL` are present.
- The worker loop (`python/opendoc_ai/workers/worker.py`) **always** emits the
  three `document.process.*` events via structured `log_event` (event name =
  the `event_type` above; payload carries the §9.4 fields —
  `processing_run_id`, `status`, `artifact_keys` when available, etc.) so the
  contract is greppable in logs even without a broker. Run state and artifacts
  are still written directly to the DB / object store (`add_artifact`,
  `ProcessingRun.status`); progress is also observable by polling
  (`GET /api/v1/runs/{id}`) or SSE (§5 below).
- When RabbitMQ is configured and available, `run_forever` installs a publish
  hook (`queue.publish`) that fans the same envelopes out under routing keys
  `job.progress` / `job.succeeded` / `job.failed`. Without a broker the events
  are log-only at INFO (DB-queue MVP, ADR-002).
- An API-side consumer that upserts on those events is still an integrator
  task — the contract above is what those consumers must accept.

---

## 4. Transport: DB queue vs RabbitMQ

| Aspect | DB queue (MVP, ADR-002) | RabbitMQ (`python/opendoc_ai/queue/rabbitmq.py`) |
|---|---|---|
| Status | **In production path** | Optional library; **not wired** into `worker.py` / `app.py` |
| Mechanism | `processing_runs` table + `claim_next_run` poll | Direct exchange `opendoc.jobs`, routing key = queue name |
| Config | `OPENDOC_DATABASE_URL`, `OPENDOC_WORKER_POLL_INTERVAL_SECONDS` (default 0.5s) | `OPENDOC_RABBITMQ_URL` / `Settings.rabbitmq_url`; `OPENDOC_RABBITMQ_QUEUE` default `opendoc.jobs` |
| Extra deps | None (SQLite default) | Optional `pika` (`RabbitMqQueue.available()` is False when missing) |
| Delivery | At-least-once via claim + `requeue_stale()` on worker boot | Persistent (`delivery_mode=2`); ACK after handler success; NACK without requeue on poison |
| Ordering | FIFO by `created_at` | Broker ordering per queue |
| Concurrency | One active worker per SQLite DB (MVP) | Multiple consumers possible |
| Failure handling | `attempt` / `worker_max_attempts`; stale `processing` requeued | DLQ / nack-no-requeue; envelope validated before publish |
| Envelope validation | Implicit (DB columns) | `validate_envelope` on every publish |
| When to use | Local / MVP / single-node | Multi-node scale-out, explicit job fan-out, backpressure |

Both transports speak the same §9.4 envelope. Swapping later must not change
the `ProcessingRun` status machine or artifact upsert rules.

---

## 5. SSE consumer contract (`python/opendoc_ai/api/sse.py`)

Endpoint: `GET /api/v1/runs/{run_id}/events` (`text/event-stream`).
Workspace-scoped via `X-Workspace`. Router is **not** mounted in
`api/app.py` by default — include `opendoc_ai.api.sse.router` explicitly
(see `docs/guides/api.md`).

The stream polls the DB (~0.3s default) and emits named SSE events. Exactly
these four event names are produced by `_sse(...)` in `sse.py`:

| SSE event name | When | Payload shape |
|---|---|---|
| `status` | status / stage / progress / attempt changed | Run snapshot: `processing_run_id`, `status`, `stage`, `progress.{completed_pages,total_pages}`, `attempt`, `error_code`, `error_message`, `updated_at` |
| `end` | terminal status reached | `{ "processing_run_id", "status" }` — terminal set: `succeeded`, `failed`, `cancelled`, `review_required` |
| `error` | run vanished mid-stream | `{ "code": "run_not_found", "processing_run_id" }` |
| `timeout` | `max_seconds` elapsed before terminal | `{ "processing_run_id", "status", "max_seconds" }` |

Before the stream opens, a missing/foreign run yields HTTP `404` with
`{"detail":"run_not_found"}` rather than an in-stream `error` frame.

Default caps: `poll_interval` 0.3s (range 0.02–10.0), `max_seconds` 300.0
(range 0.05–3600.0).

---

## 6. Idempotency rules

Queue delivery is at-least-once. Correctness depends on upserts, not on
exactly-once transport.

### 6.1 Run-level upsert by `processing_run_id`

- Every worker→API event carries `processing_run_id`.
- Consumers must **upsert** run state keyed by `processing_run_id` — never
  append a second logical run for the same id.
- Envelope `idempotency_key` defaults to `processing_run_id`
  (`build_envelope` in `python/opendoc_ai/queue/base.py`).
- Reprocess creates a **new** `processing_run_id`; old runs are immutable
  history, not overwritten.

### 6.2 Artifact unique key

- Table `artifacts` (`python/opendoc_ai/db/models.py`) has
  `UniqueConstraint("processing_run_id", "artifact_type", name="uq_run_artifact")`.
- `add_artifact` in `python/opendoc_ai/db/repository.py` implements upsert:
  if a row exists for `(processing_run_id, artifact_type)`, it updates
  `object_key` / `mime_type` / `size_bytes` / `checksum` in place.
- Retry of the same run therefore cannot create duplicate artifact rows; the
  object at `runs/{run_id}/{artifact_type}` is overwritten with the latest
  bytes.
- Worker write path: `python/opendoc_ai/workers/worker.py` →
  `store.put(...)` then `add_artifact(...)` for each artifact type.

### 6.3 HTTP request idempotency (control plane)

- Optional `Idempotency-Key` header on `POST /api/v1/documents` and
  `POST /api/v1/documents/{id}/process` (`python/opendoc_ai/api/app.py`).
- In-process cache `_IDEMPOTENCY_CACHE` returns the first `202` body for a
  repeated key (process-local; not shared across workers).
- Durable cross-process store: `IdempotencyStore` in
  `python/opendoc_ai/api/idempotency_store.py` — records under
  `system/idempotency/<sha256(key)>.json` with TTL
  `Settings.idempotency_ttl_seconds` (default 86400).

### 6.4 What is *not* idempotent yet

- Worker always **logs** `document.process.*` via `log_event`, and publishes
  them only when RabbitMQ is configured; there is no API-side MQ consumer
  upsert loop in the API today.
- SSE is read-only over the DB; it does not participate in write idempotency.

---

## 7. Related files

| Concern | File |
|---|---|
| Envelope helpers / required fields | `python/opendoc_ai/queue/base.py` |
| RabbitMQ transport (optional) | `python/opendoc_ai/queue/rabbitmq.py` |
| Worker claim / artifact upsert / run state | `python/opendoc_ai/workers/worker.py` |
| Artifact upsert SQL | `python/opendoc_ai/db/repository.py` (`add_artifact`) |
| Unique artifact constraint | `python/opendoc_ai/db/models.py` (`Artifact`) |
| SSE event names | `python/opendoc_ai/api/sse.py` |
| HTTP `Idempotency-Key` cache | `python/opendoc_ai/api/app.py` |
| Durable idempotency records | `python/opendoc_ai/api/idempotency_store.py` |
| DB-queue decision | `docs/decisions/ADR-002-worker-queue-db.md` |
| Plan §9.4 source of truth | `OpenDoc_AI_Master_Plan.md` |
| Queue contract tests | `tests/test_queue_rabbitmq.py` |
| SSE tests | `tests/test_sse.py` |
| This doc's contract test | `tests/test_events_doc.py` |
