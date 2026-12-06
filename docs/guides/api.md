# OpenDoc AI — API Reference

Full reference for the FastAPI control plane (`python/opendoc_ai/api/app.py`)
and the optional SSE router (`python/opendoc_ai/api/sse.py`).

Base URL: `http://localhost:8000` (default). OpenAPI UI: `/docs` or `/redoc`.

---

## Common headers

| Header | Required | Default | Purpose |
|---|---|---|---|
| `X-Workspace` | No | `default` | Workspace name. Created on first use. Every document/run route is scoped to it. |
| `X-Request-Id` | No | auto-generated `req_<hex>` | Echoed back in error envelopes for tracing. |
| `X-API-Key` | Only when `OPENDOC_API_KEY` is set | — | API key. See [Authentication](#authentication). |

---

## Authentication

When `OPENDOC_API_KEY` is unset (default), the API is open — suitable for
local / self-host deployments. When set, every request must carry a matching
`X-API-Key` header; otherwise the server returns `401`.

Two integration shapes are available in `opendoc_ai.api.auth`:

- `require_api_key` — FastAPI `Depends` callable.
- `ApiKeyMiddleware` — ASGI middleware for app-wide enforcement.

```bash
curl -H "X-API-Key: $OPENDOC_API_KEY" \
     -H "X-Workspace: default" \
     http://localhost:8000/healthz
```

### Browser UI authentication

The Next.js UI (`apps/web`) never holds the API key. When `OPENDOC_API_KEY`
is set, the browser calls the same-origin proxy route
`/api/proxy/*` (Next.js route handler at
`apps/web/app/api/proxy/[...path]/route.ts`) instead of calling FastAPI
cross-origin. That server-only handler:

- forwards every HTTP method and the request body verbatim to the upstream;
- injects `X-API-Key` from the **server-only** environment variable
  `OPENDOC_API_KEY` (never a `NEXT_PUBLIC_*` variable, so the secret is
  never present in the browser bundle);
- targets `OPENDOC_API_UPSTREAM` (default `http://localhost:8000`; compose
  sets it to `http://api:8000`).

Wiring:

| Variable | Scope | Meaning |
|---|---|---|
| `NEXT_PUBLIC_API_PROXY` | public (client flag) | When set (e.g. `/api/proxy`), `apps/web/lib/api.ts` resolves `API_BASE` to this same-origin prefix instead of `NEXT_PUBLIC_API_BASE`. Empty = direct mode. |
| `OPENDOC_API_KEY` | server-only | Secret injected by the proxy route as `X-API-Key`. Root `.env` / server environment only. |
| `OPENDOC_API_UPSTREAM` | server-only | FastAPI origin the proxy forwards to (default `http://localhost:8000`). |

Note: `NEXT_PUBLIC_*` values are inlined at build time — set
`NEXT_PUBLIC_API_PROXY` before `next build` (compose defaults it to
`/api/proxy` for the web service). Direct mode (no proxy) remains the
fallback for deployments that do not run the route handler.

---

## Endpoints

### `GET /healthz`

Liveness probe. No auth required.

```bash
curl http://localhost:8000/healthz
# {"status":"ok"}
```

**Response:** `200 {"status":"ok"}`

---

### `POST /api/v1/documents`

Upload a file (multipart `file`) and enqueue a processing run.

Validates magic bytes, size, page count; stores the source object; creates a
`Document`, `DocumentVersion`, and queued `ProcessingRun`.

```bash
curl -X POST http://localhost:8000/api/v1/documents \
     -H "X-Workspace: default" \
     -F "file=@report.pdf;type=application/pdf"
```

**Success:** `202 Accepted`

```json
{
  "processing_run_id": "run_0123456789abcdef",
  "document_id": "doc_0123456789abcdef",
  "status": "queued",
  "status_url": "/api/v1/runs/run_0123456789abcdef"
}
```

**Allowed types:** `application/pdf`, `image/png`, `image/jpeg` (configurable
via `OPENDOC_ALLOWED_MIME_TYPES`).

**Limits:** `OPENDOC_MAX_UPLOAD_BYTES` (default 50 MiB), `OPENDOC_MAX_PAGES`
(default 300).

**Errors:**

| HTTP | code | Meaning |
|---|---|---|
| 413 | `FILE_TOO_LARGE` | File exceeds `OPENDOC_MAX_UPLOAD_BYTES`. |
| 415 | `UNSUPPORTED_FORMAT` | Magic bytes are not PDF/PNG/JPEG, or MIME is not in the allowlist. |
| 422 | `INVALID_FILE` | Empty file, declared MIME mismatches signature, or malformed PDF. |
| 422 | `PASSWORD_PROTECTED` | Encrypted PDF. |
| 422 | `PAGE_LIMIT_EXCEEDED` | PDF has more pages than `OPENDOC_MAX_PAGES`. |

---

### `GET /api/v1/documents`

List documents in the workspace, newest first.

```bash
curl -H "X-Workspace: default" \
     "http://localhost:8000/api/v1/documents?limit=50&offset=0"
```

**Query params:**

- `limit` (int, default 50, max 200)
- `offset` (int, default 0, min 0)

**Success:** `200`

```json
{
  "items": [
    {
      "document_id": "doc_...",
      "display_name": "report.pdf",
      "status": "succeeded",
      "created_at": "2026-12-04T10:00:00+00:00"
    }
  ],
  "limit": 50,
  "offset": 0
}
```

---

### `GET /api/v1/documents/{document_id}`

Document detail plus its run history.

```bash
curl -H "X-Workspace: default" \
     http://localhost:8000/api/v1/documents/doc_0123456789abcdef
```

**Success:** `200`

```json
{
  "document_id": "doc_...",
  "display_name": "report.pdf",
  "mime_type": "application/pdf",
  "sha256": "abc...",
  "status": "succeeded",
  "runs": [
    {"processing_run_id": "run_...", "status": "succeeded"}
  ]
}
```

**Errors:** `404 {"detail":"document_not_found"}`

---

### `POST /api/v1/documents/{document_id}/process`

Queue a fresh processing run for the latest document version.

```bash
curl -X POST -H "X-Workspace: default" \
     http://localhost:8000/api/v1/documents/doc_.../process
```

**Success:** `202`

```json
{
  "processing_run_id": "run_...",
  "status": "queued",
  "status_url": "/api/v1/runs/run_..."
}
```

**Errors:**

- `404 {"detail":"document_not_found"}`
- `422 {"detail":"no_version"}` — document has no version to process.

---

### `GET /api/v1/runs/{run_id}`

Poll processing-run status and progress.

```bash
curl -H "X-Workspace: default" \
     http://localhost:8000/api/v1/runs/run_0123456789abcdef
```

**Success:** `200`

```json
{
  "processing_run_id": "run_...",
  "status": "succeeded",
  "stage": "done",
  "progress": {"completed_pages": 3, "total_pages": 3},
  "attempt": 1,
  "error_code": null,
  "error_message": null,
  "updated_at": "2026-12-04T10:00:05+00:00"
}
```

**Status values:** `queued`, `processing`, `succeeded`, `review_required`,
`failed`, `cancelled`.

**Errors:** `404 {"detail":"run_not_found"}`

---

### `GET /api/v1/runs/{run_id}/result`

Fetch the canonical document JSON for a completed run.

```bash
curl -H "X-Workspace: default" \
     http://localhost:8000/api/v1/runs/run_.../result \
     -o result.json
```

**Success:** `200` with `Content-Type: application/json`. Body is the
`CanonicalDocument` (schema v1.0, see `python/opendoc_ai/schemas/document.py`).

**Errors:**

- `404 {"detail":"run_not_found"}`
- `409 {"detail":"result_not_ready:<status>"}` — run has not produced a result yet.

---

### `GET /api/v1/runs/{run_id}/export`

Export a completed run in a rendered format.

```bash
curl -H "X-Workspace: default" \
     "http://localhost:8000/api/v1/runs/run_.../export?format=md" \
     -o output.md
```

**Query params:**

- `format` — one of `md`, `markdown`, `json`, `txt` (default `md`).

**Success:** `200` with the appropriate `Content-Type`:

- `md` / `markdown` → `text/markdown`
- `json` → `application/json` (canonical document)
- `txt` → `text/plain`

**Errors:**

- `404 {"detail":"run_not_found"}`
- `409 {"detail":"export_not_ready"}` — artifacts not yet produced.

---

### `GET /api/v1/runs/{run_id}/artifacts`

List stored artifacts produced by a run.

```bash
curl -H "X-Workspace: default" \
     http://localhost:8000/api/v1/runs/run_.../artifacts
```

**Success:** `200`

```json
{
  "items": [
    {
      "artifact_type": "canonical_document",
      "object_key": "runs/run_.../canonical_document",
      "mime_type": "application/json"
    },
    {
      "artifact_type": "markdown",
      "object_key": "runs/run_.../markdown",
      "mime_type": "text/markdown"
    },
    {
      "artifact_type": "manifest",
      "object_key": "runs/run_.../manifest",
      "mime_type": "application/json"
    }
  ]
}
```

**Errors:** `404 {"detail":"run_not_found"}`

---

### `POST /api/v1/runs/{run_id}/review`

Record a human review correction against a run.

```bash
curl -X POST -H "X-Workspace: default" \
     -H "Content-Type: application/json" \
     http://localhost:8000/api/v1/runs/run_.../review \
     -d '{"element_id": "p1_b000", "before": {"text": "..."}, "after": {"text": "..."}}'
```

**Request body:**

```json
{
  "element_id": "p1_b000",
  "before": {"text": "original"},
  "after": {"text": "corrected"}
}
```

`element_id` may be `null` for document-level notes.

**Success:** `200`

```json
{"review_event_id": "rev_0123456789abcdef"}
```

**Errors:** `404 {"detail":"run_not_found"}`

---

### `GET /api/v1/runs/{run_id}/events` (SSE, optional)

Server-Sent Events stream for live run status. This endpoint is **mounted by
default**: `app.py` includes `sse_router` whenever `opendoc_ai.api.sse`
imports successfully (the same import-guard used for the metrics router;
audit is separate middleware gated on `OPENDOC_AUDIT_ENABLED`).

```bash
curl -N -H "X-Workspace: default" \
     "http://localhost:8000/api/v1/runs/run_.../events?poll_interval=0.3&max_seconds=300"
```

**Query params:**

- `poll_interval` (float, default 0.3, range 0.02–10.0) — seconds between DB polls.
- `max_seconds` (float, default 300.0, range 0.05–3600.0) — stream duration cap.

**Event types:**

- `event: status` — run snapshot (same shape as `GET /api/v1/runs/{id}`).
- `event: end` — terminal status reached (`succeeded`, `failed`, `cancelled`, `review_required`).
- `event: timeout` — `max_seconds` elapsed before a terminal status.
- `event: error` — run vanished mid-stream.

**Errors:** `404 {"detail":"run_not_found"}` (returned before the stream opens).

---

## Error envelope

Upload-validation errors use a structured envelope:

```json
{
  "code": "FILE_TOO_LARGE",
  "message": "File is 60000000 bytes; limit is 52428800 bytes.",
  "request_id": "req_abc123",
  "details": {}
}
```

Lookup / state errors (e.g. missing document) use FastAPI's default
`HTTPException` shape:

```json
{"detail": "document_not_found"}
```

---

## Error code → HTTP status map

| code | HTTP | Trigger |
|---|---|---|
| `FILE_TOO_LARGE` | 413 | Upload exceeds `OPENDOC_MAX_UPLOAD_BYTES`. |
| `UNSUPPORTED_FORMAT` | 415 | Magic bytes not PDF/PNG/JPEG, or MIME not in allowlist. |
| `INVALID_FILE` | 422 | Empty file, declared-MIME mismatch, malformed PDF. |
| `PASSWORD_PROTECTED` | 422 | Encrypted PDF. |
| `PAGE_LIMIT_EXCEEDED` | 422 | PDF page count exceeds `OPENDOC_MAX_PAGES`. |

---

## Run lifecycle

```text
queued ──▶ processing ──▶ succeeded
                     ├──▶ review_required
                     └──▶ failed
```

- The worker (`python -m opendoc_ai.workers.worker`) claims queued runs, runs
  the pipeline, writes artifacts, and updates the run status.
- Stale `processing` runs older than 600 s are re-queued on worker startup
  (up to `OPENDOC_WORKER_MAX_ATTEMPTS`, default 3).
- After exhausting retries, the run moves to `failed` with
  `error_code = RESOURCE_LIMIT_EXCEEDED`.

---

## Configuration

All settings are `OPENDOC_*` environment variables. See `.env.example` and
`python/opendoc_ai/config.py`.

| Variable | Default | Meaning |
|---|---|---|
| `OPENDOC_DATA_DIR` | `data` | Object store + DB root. |
| `OPENDOC_DATABASE_URL` | `sqlite:///./data/opendoc.db` | SQLAlchemy URL. |
| `OPENDOC_MAX_UPLOAD_BYTES` | `52428800` | Upload cap. |
| `OPENDOC_MAX_PAGES` | `300` | Page cap. |
| `OPENDOC_DEFAULT_PIPELINE_PROFILE` | `balanced-v1` | Recorded in output. |
| `OPENDOC_RENDER_DPI` | `200` | Rasterization DPI for OCR. |
| `OPENDOC_ENABLE_OCR` | `true` | Try an OCR engine on scanned pages. |
| `OPENDOC_OCR_LANGUAGE` | `vie+eng` | OCR language hint. |
| `OPENDOC_WORKER_POLL_INTERVAL_SECONDS` | `0.5` | Worker idle poll. |
| `OPENDOC_WORKER_MAX_ATTEMPTS` | `3` | Retry budget. |
| `OPENDOC_API_KEY` | unset | When set, requires `X-API-Key` on every request. |

---

## OpenAPI contract

The machine-readable contract lives at
[`packages/contracts/openapi.yaml`](../../packages/contracts/openapi.yaml).
The FastAPI app also serves it at `/openapi.json`.
