# Architecture Overview

This document is the honest, code-grounded view of how OpenDoc AI is laid out
today. It is meant to be read alongside the root `README.md` (which carries the
status table and the gap audit against the Master Plan) and the ADRs under
`docs/decisions/`.

---

## 1. Topology

```
                  +-----------------------------+
                  |  Next.js UI (apps/web)      |
                  |  upload / list / run detail |
                  +--------------+--------------+
                                 | HTTP (NEXT_PUBLIC_API_BASE)
                                 v
   +-------------------------------------------------------------+
   |  FastAPI control plane (python/opendoc_ai/api/app.py)       |
   |  /documents  /runs/{id}  /export  /artifacts  /review       |
   |  (sse_router included when importable; ApiKeyMiddleware     |
   |   added only when OPENDOC_API_KEY is set)                   |
   +--------------------------+----------------+-----------------+
                              | SQLAlchemy     | ObjectStore
                              v                v
               +-------------------+   +-------------------------+
               |  Database         |   |  Object storage         |
               |  SQLite (default) |   |  LocalObjectStore       |
               |  or Postgres      |   |  (data/objects)         |
               |  workspaces, docs,|   |  or S3 (boto3, opt.)    |
               |  versions, runs,  |   +-------------------------+
               |  artifacts, review|
               +--------+----------+
                        | claims queued runs
                        v
   +-------------------------------------------------------------+
   |  Background worker (python -m opendoc_ai.workers.worker)    |
   |  claim -> run_pipeline -> write artifacts -> update state   |
   |  (sandboxed child via run_with_limits; in-process only      |
   |   under test monkeypatch)                                   |
   +--------------------------+----------------------------------+
                              v
   +-------------------------------------------------------------+
   |  Pipeline (python/opendoc_ai/pipeline.py)                   |
   |  load bytes -> per-page route -> native parse / OCR         |
   |  -> quality -> canonical JSON + manifest + markdown         |
   |                                                             |
   |  engines/:  native_pdf (only one installed by default)      |
   |  supporting modules (library, not all wired):               |
   |    layout, tables, extraction (KIE), lang, preprocessing,   |
   |    security, observability                                  |
   +-------------------------------------------------------------+
```

The plan tree (`OpenDoc_AI_Master_Plan.md` SS 21) calls for a NestJS control
plane under `apps/api` and a separate `services/ai-worker`. The actual
deployment is a single Python package: the FastAPI app, the worker, and the
pipeline all live under `python/opendoc_ai/`. This is a deliberate deviation
from the documented tree; the runtime behavior is what the tests exercise.

---

## 2. Layers

| Layer | Location | Responsibility | Wired? |
|---|---|---|---|
| API | `python/opendoc_ai/api/app.py` | HTTP routes, workspace resolution, upload validation, run lifecycle | Yes |
| Auth | `python/opendoc_ai/api/auth.py` | `require_api_key` dependency, `ApiKeyMiddleware` | **Conditional** -- imported; `ApiKeyMiddleware` only when `OPENDOC_API_KEY` set |
| SSE | `python/opendoc_ai/api/sse.py` | `GET /runs/{id}/events` event stream | **Yes** -- mounted when importable |
| Worker | `python/opendoc_ai/workers/worker.py` | Claim queued runs, run pipeline, persist artifacts, update state | Yes |
| Worker metrics | `python/opendoc_ai/workers/metrics.py` | In-process counters / duration summaries | **Yes** -- `process_one` records via `get_worker_metrics()` |
| Pipeline | `python/opendoc_ai/pipeline.py` | Orchestrate parse/OCR/quality/artifacts | Yes |
| Engines | `python/opendoc_ai/engines/` | Native PDF, OCR adapters, render | Native only; OCR import-guarded |
| Routing | `python/opendoc_ai/routing/` | Per-page native vs OCR/hybrid decision | Yes |
| Layout | `python/opendoc_ai/layout/` | Heuristic block classifier | **No** -- called conditionally, often a no-op |
| Tables | `python/opendoc_ai/tables/` | `page.find_tables()` wrapper | **No** -- called conditionally, silently skipped |
| Extraction / KIE | `python/opendoc_ai/extraction/` | Rule-based field extraction + evidence | **No** -- never invoked by pipeline/API/worker |
| Preprocessing | `python/opendoc_ai/preprocessing/` | Grayscale, deskew, denoise, threshold | **No** -- never imported by pipeline |
| Quality | `python/opendoc_ai/quality/` | `run_quality_checks` + `run_extra_rules` | **Partial** -- only `run_quality_checks` is called |
| Export | `python/opendoc_ai/export/` | Markdown, plain text, HTML, JSON, tables, chunks | **Partial** -- `text.py` exists but `/export?format=txt` returns Markdown |
| Language | `python/opendoc_ai/lang/` | Heuristic vi/en detection + rich detector | **Partial** -- pipeline uses a one-liner; rich module is dead code |
| Security | `python/opendoc_ai/security/` | Process sandbox, object-key validation | **Yes** -- `worker.py` and `queue_consumer.py` call `run_with_limits` |
| Observability | `python/opendoc_ai/observability/` | One-line JSON logging with redaction | **Yes** -- `worker.py` calls `configure_logging` / `log_event` |
| Eval | `python/opendoc_ai/eval/` | CER/WER/field/table metrics | Yes (library)
| DB | `python/opendoc_ai/db/` | SQLAlchemy models, repository, migrations, session | Yes |
| Storage | `python/opendoc_ai/storage/` | `LocalObjectStore`, `S3ObjectStore` (boto3-guarded) | Local yes; S3 optional |
| CLI | `python/opendoc_ai/cli.py` | `opendoc parse / batch / validate / info` | Yes |

---

## 3. Data flow (happy path)

1. **Upload.** Client POSTs multipart to `/api/v1/documents` with
   `X-Workspace`. `validate_upload` checks magic bytes, size, page count,
   password. On success the handler writes the bytes to
   `validated/{workspace}/{doc_id}/{version_id}/source{ext}` via
   `LocalObjectStore.put`, creates `Document`, `DocumentVersion`, and
   `ProcessingRun` rows, and returns `202` with the `processing_run_id`.

2. **Claim.** The worker polls `claim_next_run` every
   `OPENDOC_WORKER_POLL_INTERVAL_SECONDS` (default 0.5s). On startup it also
   calls `requeue_stale` to move stuck `processing` runs back to `queued`
   (or to `failed` if they have exhausted `worker_max_attempts`).

3. **Pipeline.** `run_pipeline` opens the bytes with `pymupdf.open(filetype='pdf')`,
   iterates pages, calls `decide_route` per page, and branches:

   - `native`: extract text + bboxes via `NativePdfEngine`, optionally replace
     with layout-classified elements if `_same_text` holds.
   - otherwise: render at `render_dpi`, call `ocr_engine.recognize` if one is
     registered, fall back to native text if OCR produced nothing.

   Table elements are appended if `pymupdf` exposes `find_tables`. Per-page
   language is set with a one-line diacritic heuristic. `run_quality_checks`
   emits `EMPTY_PAGE` / `EMPTY_DOCUMENT` and the terminal status.

4. **Artifacts.** The worker writes three artifacts per run:
   `canonical_document` (JSON), `markdown`, `manifest`. Each is stored at
   `runs/{run_id}/{artifact_type}` and recorded in the `Artifact` table.

5. **Terminal state.** The run is marked `succeeded`, `review_required`, or
   `failed`; the document's `status` mirrors it.

---

## 4. What is *not* in the data flow

These are modules that exist and are unit-tested but are **not on the primary
document-processing path** above. A few (Auth, SSE) are wired into the API
conditionally and noted as such:

- `api/auth.py` -- API-key enforcement. Auth is **conditional**: the API is
  open when `OPENDOC_API_KEY` is unset, and `ApiKeyMiddleware` enforces
  `X-API-Key` when it is set. `X-Workspace` is trusted as-is only in
  dev/no-auth mode.
- `api/sse.py` -- live status stream. Mounted by default when importable
  (`app.include_router(_SSE_ROUTER)` in `app.py`).
- `extraction/kie.py` -- rule-based field extraction. Never invoked.
- `preprocessing/image.py` -- deskew/denoise/threshold. Never imported by the
  pipeline; `Page.deskew_angle_deg` is hardcoded `0.0`.
- `lang/detect.py` -- the rich language detector. Pipeline uses a one-liner.
- `quality/rules.py` (`run_extra_rules`) -- duplicate-text, reading-order,
  low-confidence detectors. Never called.
- `observability/logging.py` -- structured JSON logger. The API does not call
  it, but the worker does (`configure_logging` / `log_event` in
  `workers/worker.py`).
- `export/text.py` -- real plain-text renderer. `/export?format=txt` returns
  Markdown instead.
- `db/migrations.py` (`ensure_schema`) -- migration runner. Production calls
  `init_db()` which only runs `create_all`; registered `MIGRATIONS` entries
  (currently version 1) are applied only when `ensure_schema` is invoked
  explicitly. See `docs/operations/migrations.md` for the full semantics and
  Alembic path.

---

## 5. Storage layout

```
data/
  opendoc.db                  # SQLite database (default)
  objects/
    validated/                # uploaded source files
      {workspace}/{doc_id}/{version_id}/source{ext}
    runs/
      {run_id}/canonical_document
      {run_id}/markdown
      {run_id}/manifest
```

When `OPENDOC_S3_*` is set and `boto3` is importable, `S3ObjectStore` is used
instead. The quarantine/validated staging handshake described in the Master
Plan (SS 13.2) is not implemented; uploads go straight to `validated/`.

---

## 6. Database schema (summary)

Six tables, all under `python/opendoc_ai/db/models.py`:

- `Workspace` (id, name, created_at)
- `Document` (id, workspace_id FK, display_name, mime_type, file_size_bytes,
  sha256, status, created_at, updated_at)
- `DocumentVersion` (id, document_id FK, version_number, source_object_key,
  sha256, page_count, created_at)
- `ProcessingRun` (id, document_version_id FK, workspace_id FK,
  pipeline_profile, engine_name, engine_version, status, stage, attempt,
  total_pages, completed_pages, result_key, error_code, error_message_safe,
  metrics_json, started_at, completed_at, created_at)
- `Artifact` (id, processing_run_id FK, artifact_type, object_key, mime_type,
  size_bytes, checksum, created_at)
- `ReviewEvent` (id, processing_run_id FK, reviewer_id, element_id, before,
  after, created_at)

Indexes: `workspace_id`, `sha256`, `status`, `artifact_type`,
`processing_run_id`, `document_version_id` are indexed. `created_at` columns
on all six tables are **not** indexed (plan SS 12.2 calls for it).

---

## 7. Configuration

All settings are `OPENDOC_*` environment variables, read by
`pydantic-settings` in `python/opendoc_ai/config.py`. Defaults are baked in
so the stack starts with zero configuration. The plan's fail-fast-on-default-
credentials rule (SS 17.6) is **not** enforced.

---

## 8. What the tests cover

290 tests across ~35 modules (2 skipped). The suite exercises schema contracts, upload
validation, routing, quality rules, exports, KIE, evidence, metrics, sandbox,
storage, SSE, API e2e, Dockerfiles, compose, and the Makefile.

Notable gaps vs the Master Plan:

- No golden-file regression tests on canonical JSON.
- No `requeue_stale` / dead-letter integration test.
- No crash/OOM parser regression test.
- No benchmark report checked into the repo.
- No OCR engine actually exercised end-to-end on a real document.

---

## 9. Where to look next

- Root `README.md` -- status table and the gap audit against the Master Plan.
- `docs/decisions/ADR-001..005` -- canonical coordinates, worker queue, storage
  local-first, schema versioning, optional engines.
- `OpenDoc_AI_Master_Plan.md` -- the full blueprint this code is measured
  against.
- `apps/web/README.md` -- the UI scaffold.
