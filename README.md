# OpenDoc AI

Self-hosted **Document Intelligence Engine**: turn documents into structured,
traceable, machine-readable output. The stack is a Python core (PDF parsing,
routing, optional OCR, quality checks, exports), a FastAPI control plane, a
background worker, a Next.js review UI scaffold, and a Docker Compose topology.

> **Status: working vertical slice.** Native PDF text extraction and the full
> async job path (upload -> queue -> worker -> artifacts -> export) work end to
> end and are covered by 290 passing tests (2 skipped). Scanned-document OCR is wired in
> the pipeline but **no OCR engine is installed by default** -- without
> `pytesseract`/`paddleocr`/`docling`, scanned pages fall back to the native
> text layer (which is empty on a pure scan) and the run emits an
> `OCR_UNAVAILABLE` warning. Layout classification, table extraction, rule-based
> KIE, preprocessing, sandboxing, structured logging, and worker metrics exist
> as library modules with unit tests but are **not called by the production
> pipeline or worker** (see [Known gaps vs Master Plan](#known-gaps-vs-master-plan)).
> The Next.js UI is a functional scaffold, not a finished product.

---

## What actually works today

| Area | State | Notes |
|---|---|---|
| Upload validation | **Works** | PDF/PNG/JPEG magic-byte check, size/page limits, sha256, password-protected PDFs rejected. Tested. |
| Native PDF extraction | **Works** | PyMuPDF text layer -> canonical elements with bboxes. This is the only engine exercised in production. |
| Per-page routing | **Works** | Native vs OCR/hybrid heuristic incl. invisible pre-baked OCR-layer detection. Tested. |
| OCR | **Library only** | Pipeline calls `ocr_engine.recognize` when one is registered, but **no engine is installed by default** (`pytesseract`, `paddleocr`, `docling` all fail to import). Without one, scanned pages produce empty output. |
| Canonical JSON (v1.0) | **Works** | Pydantic models, provenance, warnings, quality metrics. Tested. |
| Exports (md / json) | **Works** | Markdown and JSON branches in `/runs/{id}/export` are correct. |
| Export `format=txt` | **Partial** | The `txt` branch of `/runs/{id}/export` calls `to_markdown(doc)` and returns it as `text/plain`. A real plain-text renderer exists at `python/opendoc_ai/export/text.py` but is not wired into the HTTP endpoint. |
| Async jobs | **Works** | FastAPI -> DB queue -> worker loop -> object store artifacts. At-least-once semantics via `requeue_stale`. Tested. |
| Quality checks | **Partial** | `run_quality_checks` emits `EMPTY_PAGE` / `EMPTY_DOCUMENT` and computes `succeeded` / `review_required` / `failed`. The richer `run_extra_rules` (duplicate text, reading order, low confidence) is **never called** by the pipeline. |
| Storage | **Works** | `LocalObjectStore` is the default; `S3ObjectStore` is import-guarded on `boto3` (not installed). |
| Database | **Works** | SQLite by default; SQLAlchemy models + migrations module. `init_db()` only runs `create_all`; `ensure_schema` (the migration runner) is exercised by tests but **not invoked at production startup**. |
| CLI | **Works** | `opendoc parse / batch / validate / info`. The CLI runs `NativePdfEngine` directly (no routing/OCR). |
| Next.js UI | **Scaffold** | Upload + document list + run detail (status polling, bbox overlay, table review, export link). No dedicated document-detail route. |
| Layout / tables / KIE | **Library only** | Modules exist and are unit-tested; pipeline calls them in guarded `try/except` blocks but adoption is conditional (layout only replaces native when text matches; tables are additive; KIE is not invoked at all). |
| SSE live status | **Library only** | `opendoc_ai.api.sse.router` defines `GET /runs/{id}/events` and is unit-tested, but `app.py` never imports or mounts it. Dead code in the served application. |
| API-key auth | **Library only** | `opendoc_ai.api.auth` provides `require_api_key` + `ApiKeyMiddleware`, unit-tested, but `app.py` does not import either. `OPENDOC_API_KEY` has no effect on the served API -- every endpoint is open. |
| Preprocessing (deskew/denoise) | **Library only** | `preprocessing/image.py` is tested but never imported by `pipeline.py`; `Page.deskew_angle_deg` is hardcoded `0.0`. |
| Sandboxed parsing | **Library only** | `security/sandbox.run_with_limits` is tested but never called -- the worker runs `run_pipeline` in-process. |
| Structured logging | **Library only** | `observability/logging.py` is tested but neither `api/app.py` nor `workers/worker.py` call `configure_logging` / `log_event`. |
| Worker metrics | **Library only** | `workers/metrics.WorkerMetrics` is tested but the worker loop never calls `record_job_started` / `record_duration`, and there is no `/metrics` HTTP endpoint. |
| Language detection | **Partial** | Pipeline uses a one-line diacritic heuristic (`'vi' if any of ăâđêôơư else 'en'`). The richer `lang/detect.py` module is tested but never imported by the pipeline. |
| PNG/JPEG ingestion | **Partial** | Validation accepts PNG/JPEG; the pipeline opens every upload as PDF via `pymupdf.open(filetype='pdf')`. A real PNG fed to `run_pipeline` produces `mime='application/pdf'`, 0 elements, and `EMPTY_PAGE`/`EMPTY_DOCUMENT` warnings. |
| Benchmark runner | **Works (unused)** | `benchmarks/runner.py` runs when invoked manually, but no benchmark has been saved to the repo and `benchmarks/reports/` does not exist. The `Makefile` `benchmark` target points at the wrong module (`opendoc_ai.eval.runner`). |
| Golden dataset | **Small** | 10 synthetic Vietnamese PDFs in `datasets/samples/` with `ground_truth_text` and `ground_truth_fields`. No bounding boxes, reading order, element labels, or table annotations. Plan calls for 50-100. |

**Honest limits.** The processing pipeline currently opens every upload as PDF.
PNG/JPEG uploads pass validation but are not parsed end to end. There is no LLM
in the default path; `OPENDOC_LLM_PROVIDER` is opt-in and unused unless set.
KIE extraction is purely regex-based (`extraction/kie.py`); no LLM extraction
strategy is implemented. No OCR engine has actually been run on any document in
this repository.

---

## Architecture

```text
                         +--------------------------------------+
                         |        Next.js UI                    |
                         |  apps/web (App Router, R18)          |
                         |  upload / list / run detail          |
                         +------------------+-------------------+
                                            | HTTP (NEXT_PUBLIC_API_BASE)
                                            v
   +--------------------------------------------------------------------+
   |                  FastAPI control plane                             |
   |  python/opendoc_ai/api/app.py                                      |
   |  /documents / /runs/{id} / /export / /artifacts / /review          |
   |  (sse.py and auth.py exist as library modules but are NOT mounted) |
   +---------------------------+---------------------------+------------+
                               | SQLAlchemy                | ObjectStore
                               v                           v
                    +---------------------+      +-------------------------+
                    |  Database           |      |  Object storage         |
                    |  SQLite (default)   |      |  LocalObjectStore       |
                    |  or Postgres        |      |  (data/objects)         |
                    |  workspaces, docs,  |      |  or S3 (boto3, opt.)    |
                    |  versions, runs,    |      +-------------------------+
                    |  artifacts, review  |
                    +----------+----------+
                               | claims queued runs
                               v
   +--------------------------------------------------------------------+
   |                 Background worker                                  |
   |  python -m opendoc_ai.workers.worker                               |
   |  claim -> run_pipeline -> write artifacts -> update run state      |
   |  (runs in-process; sandbox.run_with_limits is NOT called)          |
   +----------------------------+---------------------------------------+
                                v
   +--------------------------------------------------------------------+
   |                    Pipeline (pipeline.py)                          |
   |  load bytes -> per-page route -> native parse / OCR -> quality     |
   |  -> canonical JSON + manifest + markdown artifacts                 |
   |                                                                    |
   |  engines/:  native_pdf (only one installed by default)             |
   |  supporting modules (library, not all wired): layout, tables,      |
   |  extraction (KIE), lang, preprocessing, security, observability    |
   +--------------------------------------------------------------------+
```

**Layering rule:** the domain never imports a vendor SDK directly. Engines live
under `engines/`, storage under `storage/`, and each adapter inverts its own
page transforms before writing a bbox.

---

## Quickstart (local, no Docker)

Requires **Python 3.12** and (for the UI) **Node 20**.

### 1. Python environment

```bash
uv venv .venv
. .venv/bin/activate
uv pip install -e ".[dev]"

# The API and worker additionally need these -- the minimal pyproject only
# pins pydantic + pymupdf, so the server dependencies are not installed by
# `pip install -e .` alone:
uv pip install fastapi uvicorn "python-multipart" sqlalchemy pydantic-settings
```

Or with plain `pip` / the Makefile:

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -U pip && pip install -e ".[dev]"
pip install fastapi uvicorn "python-multipart" sqlalchemy pydantic-settings
# or: make install   (creates the venv and installs the package + dev deps)
```

### 2. Run the API

```bash
export PYTHONPATH=$PWD/python
uvicorn opendoc_ai.api.app:app --host 127.0.0.1 --port 8000 --reload
# or: make run-api
```

Health check: `curl http://127.0.0.1:8000/healthz` -> `{"status":"ok"}`.
DB and object storage are created under `./data/` on first start.

### 3. Run the worker (separate terminal)

```bash
. .venv/bin/activate
export PYTHONPATH=$PWD/python
python -m opendoc_ai.workers.worker
# or: make run-worker
```

The worker claims queued runs and produces artifacts. Without it, uploads stay
`queued`.

### 4. Run the web UI (separate terminal)

```bash
cd apps/web
npm install
NEXT_PUBLIC_API_BASE=http://localhost:8000 npm run dev
# or: make run-web
```

Open http://localhost:3000. See [`apps/web/README.md`](apps/web/README.md) for details.

### 5. Or use the CLI

```bash
. .venv/bin/activate
export PYTHONPATH=$PWD/python

opendoc info    tests/fixtures/simple.pdf
opendoc parse   tests/fixtures/simple.pdf --json /tmp/out.json --md /tmp/out.md
opendoc batch   ./pdfs --out ./out
opendoc validate tests/fixtures/simple.pdf
```

> The CLI runs `NativePdfEngine` directly (no OCR/routing). The API + worker
> run the full `run_pipeline` (routing + optional OCR).

### Optional: install an OCR engine

Without one of these, scanned pages produce empty output:

```bash
# Tesseract (system package + Python binding)
sudo apt install tesseract-ocr tesseract-ocr-vie
uv pip install pytesseract

# PaddleOCR (heavier, better on Vietnamese)
uv pip install paddleocr paddlepaddle

# Docling (alternative engine)
uv pip install docling
```

---

## Docker Compose

The stack topology is defined in [`docker-compose.yml`](docker-compose.yml):
`api`, `worker`, `web`, plus optional `postgres` and `s3` (SeaweedFS) profiles.
Images are built from `infra/docker/Dockerfile.api`, `Dockerfile.worker`, and
`Dockerfile.web`.

```bash
cp .env.example .env          # every value has a safe default
docker compose up --build     # api :8000, web :3000, SQLite under ./data
```

Optional profiles:

```bash
docker compose --profile postgres up --build   # then set OPENDOC_DATABASE_URL
docker compose --profile s3 up --build         # then point OPENDOC_S3_* at s3:8333
```

**Caveats.** The compose file uses `POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:-changeme}`
-- a hardcoded default. The plan requires compose to refuse to start with default
credentials; this is not enforced. TLS is not configured anywhere (Postgres on
`0.0.0.0:5432`, SeaweedFS on `0.0.0.0:8333`, API on plain HTTP `:8000`). The
`web` service builds with `context: .` and `dockerfile: infra/docker/Dockerfile.web`;
verify that Dockerfile exists and expects the repo root as context before relying
on `docker compose up` for the UI.

---

## API endpoints

All document/run routes are workspace-scoped via the `X-Workspace` header
(default `default`). Uploads return `202` and are processed asynchronously.
**Auth is not enabled** -- the `X-Workspace` header is trusted as-is; any caller
can impersonate any workspace.

| Method | Path | Purpose | Success |
|---|---|---|---|
| GET | `/healthz` | Liveness probe | `200 {"status":"ok"}` |
| POST | `/api/v1/documents` | Upload a file (multipart `file`) | `202` -> `processing_run_id`, `document_id`, `status_url` |
| GET | `/api/v1/documents` | List documents (`limit`, `offset`) | `200` items page |
| GET | `/api/v1/documents/{id}` | Document detail + its runs | `200`; `404` if missing |
| POST | `/api/v1/documents/{id}/process` | Queue a re-process of the latest version | `202` -> `processing_run_id` |
| GET | `/api/v1/runs/{id}` | Run status + page progress + error fields | `200`; `404` if missing |
| GET | `/api/v1/runs/{id}/result` | Raw canonical JSON result | `200`; `409` if not ready |
| GET | `/api/v1/runs/{id}/export` | Export (`?format=md\|markdown\|json\|txt`) | `200`; `409` if not ready |
| GET | `/api/v1/runs/{id}/artifacts` | List artifact keys + MIME types | `200` (note: response includes internal `object_key` values) |
| POST | `/api/v1/runs/{id}/review` | Record a review event (before/after JSON) | `200` -> `review_event_id` |

**Missing vs the Master Plan.** `DELETE /documents/{id}`, `GET /documents/{id}/runs`,
`GET /runs/{id}/pages/{n}`, `POST /documents/{id}/complete-upload`, and the
quarantine/validated staging handshake do not exist. The `POST /documents`
endpoint writes directly to `validated/` instead of returning a presigned POST
policy to `quarantine/`.

**Error envelope.** The plan requires `{code, message, request_id, details}` on
every error. In practice only the upload `ValidationError` path uses the
`_error()` helper; 404/409/422 from other handlers return FastAPI's default
`{"detail": ...}`.

**Available but not mounted by default**

- `GET /api/v1/runs/{id}/events` -- Server-Sent Events status stream
  (`opendoc_ai.api.sse.router`). To enable:
  ```python
  from opendoc_ai.api.app import app
  from opendoc_ai.api.sse import router as sse_router
  app.include_router(sse_router)
  ```
- `opendoc_ai.api.auth` -- `require_api_key` dependency and `ApiKeyMiddleware`.
  Setting `OPENDOC_API_KEY` requires `X-API-Key` on every request. **Not
  mounted in `app.py` today.**

Run lifecycle: `queued -> processing -> succeeded | review_required | failed`
(retries up to `OPENDOC_WORKER_MAX_ATTEMPTS`; stale `processing` runs are
re-queued on worker restart).

---

## Canonical schema (v1.0)

Source of truth: [`python/opendoc_ai/schemas/document.py`](python/opendoc_ai/schemas/document.py).
`schema_version` is the **string** `"1.0"`, never an integer.

```text
CanonicalDocument
+-- schema_version: str = "1.0"
+-- document: DocumentMeta   { id, source_name, mime_type, sha256, page_count, languages[] }
+-- processing: Processing   { processing_run_id, engine, engine_version,
|                              pipeline_profile, model_versions{}, started_at, completed_at }
+-- pages: Page[]
|   +-- page_number, width, height
|   +-- bbox_reference = "crop_box"
|   +-- coordinate_space (default page_points_top_left)
|   +-- rendered_image_key, render_dpi
|   +-- applied_rotation_deg, deskew_angle_deg
|   +-- elements: Element[]
|       +-- id, type (ElementType enum), text, reading_order
|       +-- bbox { x0, y0, x1, y1, coordinate_space, origin }
|       +-- confidence { value, kind, calibrated }
|       +-- provenance { engine, model, page_number, source_region_id }
|       +-- parent_id, children[], attributes{}
|       +-- table fields: row_count, column_count, cells[TableCell],
|                         header_rows[], structure_status, html_artifact
+-- warnings: Warning[]      { code, message, page_number }
+-- artifacts: Artifact[]    { artifact_type, object_key, mime_type, size_bytes, checksum }
```

`ElementType`: `title, section_heading, paragraph, list, list_item, table,
table_row, table_cell, figure, image, caption, formula, header, footer,
footnote, page_number, key_value, unknown`.

Quality status is `succeeded`, `review_required`, or `failed`. Warning codes
declared in the schema include `EMPTY_PAGE`, `EMPTY_DOCUMENT`,
`LOW_TEXT_COVERAGE`, `OCR_LOW_CONFIDENCE`, `DUPLICATE_TEXT_SUSPECTED`,
`READING_ORDER_AMBIGUOUS`, `OCR_UNAVAILABLE`, `OCR_FAILED`. In the running
pipeline only `EMPTY_PAGE`, `EMPTY_DOCUMENT`, `OCR_UNAVAILABLE`, and
`OCR_FAILED` are actually emitted; the others require `run_extra_rules`, which
is not called.

---

## Coordinate rules (enforced in code)

1. **One frame.** CropBox-relative points, origin **top-left**, y growing
   **down**. `Page.width` / `Page.height` are the **rotated** CropBox
   dimensions, so a normalized bbox always denormalizes with them.
2. **One field name.** Every bbox carries `coordinate_space`
   (`normalized_0_1` or `page_points_top_left`) and `origin` (`top_left`).
   Elements produced by the pipeline use `normalized_0_1` by default; a page
   declares `page_points_top_left`.
3. **Adapters invert transforms.** Render scale, rotation, deskew, and CropBox
   offset are undone inside the adapter *before* writing a bbox. Raw boxes, if
   kept, go in `attributes.raw_bbox`.
4. **Rotation proof.** PyMuPDF returns text bboxes in the unrotated frame;
   `page.rect` is the rotated CropBox. The pipeline multiplies by
   `page.rotation_matrix`, then divides by `page.rect` size. See
   [`docs/decisions/ADR-001-canonical-coordinates.md`](docs/decisions/ADR-001-canonical-coordinates.md).
5. **One work unit.** `processing_run_id`. There is no `job_id`.

---

## Configuration

All settings are `OPENDOC_*` environment variables (see `.env.example`), read by
`pydantic-settings` in [`python/opendoc_ai/config.py`](python/opendoc_ai/config.py).

| Variable | Default | Meaning |
|---|---|---|
| `OPENDOC_DATA_DIR` | `data` | Object store + DB root |
| `OPENDOC_DATABASE_URL` | `sqlite:///./data/opendoc.db` | SQLAlchemy URL |
| `OPENDOC_MAX_UPLOAD_BYTES` | `52428800` (50 MiB) | Upload cap |
| `OPENDOC_MAX_PAGES` | `300` | Page cap |
| `OPENDOC_RENDER_DPI` | `200` | Rasterization DPI for OCR |
| `OPENDOC_ENABLE_OCR` | `true` | Try an OCR engine on scanned pages |
| `OPENDOC_OCR_LANGUAGE` | `vie+eng` | OCR language hint |
| `OPENDOC_DEFAULT_PIPELINE_PROFILE` | `balanced-v1` | Recorded in output |
| `OPENDOC_WORKER_POLL_INTERVAL_SECONDS` | `0.5` | Worker idle poll |
| `OPENDOC_WORKER_MAX_ATTEMPTS` | `3` | Retry budget |
| `OPENDOC_S3_*` | unset | Switch to S3-compatible storage (requires `boto3`) |
| `OPENDOC_LLM_PROVIDER` / `OPENDOC_LLM_API_KEY` | unset | Opt-in, unused by default |
| `OPENDOC_API_KEY` | unset | Intended to enable API-key auth; **not enforced** because `app.py` does not mount `ApiKeyMiddleware` |

---

## Tests

```bash
. .venv/bin/activate
export PYTHONPATH=$PWD/python
python -m pytest -q
# or: make test
```

Run a single module:

```bash
python -m pytest tests/test_native_pdf.py -q
```

The suite has ~35 test modules / 290 test cases (2 skipped) covering schema contracts,
upload validation, routing, quality rules, exports, KIE, evidence, metrics,
sandbox, storage, SSE, API e2e, Dockerfiles, compose, and the Makefile. CI
([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs pytest on Python
3.12 and a Next.js typecheck on Node 20.

**Notable test gaps vs the Master Plan.** No golden-file regression tests, no
`requeue_stale` / dead-letter integration test, no crash/OOM parser regression,
no benchmark report checked into the repo, no OCR engine actually exercised
end-to-end on a real document.

---

## Project layout

```text
python/opendoc_ai/
+-- schemas/         # canonical document contract (Pydantic v1.0)
+-- pipeline.py      # load -> route -> parse/OCR -> quality -> artifacts
+-- engines/         # native_pdf, docling (opt.), ocr/{tesseract, paddle}, render
+-- ingestion/       # upload validation (magic bytes, limits)
+-- routing/         # native vs OCR/hybrid page decision
+-- layout/          # heuristic block classifier (library, not wired)
+-- tables/          # page.find_tables() wrapper (library, not wired)
+-- extraction/      # rule-based KIE + evidence linking (library, not wired)
+-- preprocessing/   # grayscale/denoise/deskew/threshold (library, not wired)
+-- quality/         # quality checks + extra rules (extra rules not wired)
+-- export/          # markdown, text, html, json, tables, chunks
+-- lang/            # heuristic vi/en detection (rich module not wired)
+-- security/        # process sandbox + object-key validation (sandbox not wired)
+-- observability/   # one-line JSON logging with redaction (not wired)
+-- eval/            # CER/WER/field/table metrics + benchmark runner
+-- db/              # SQLAlchemy models, repository, migrations, session
+-- storage/         # LocalObjectStore, S3ObjectStore (boto3-guarded)
+-- workers/         # worker loop + in-process metrics (metrics not wired)
+-- api/             # FastAPI app, SSE router, API-key auth (SSE/auth not mounted)
+-- cli.py           # opendoc parse|batch|validate|info

apps/web/            # Next.js 14 + React 18 + Tailwind UI scaffold
packages/contracts/  # openapi.yaml (control-plane API contract)
infra/docker/        # Dockerfile.api, Dockerfile.worker, Dockerfile.web
tests/               # pytest suite + deterministic PDF fixtures
docs/                # decisions (ADR), learning log, error log, guides
docker-compose.yml   # api + worker + web (+ optional postgres/s3)
```

---

## Known gaps vs Master Plan

The project tracks a detailed master plan in
[`OpenDoc_AI_Master_Plan.md`](OpenDoc_AI_Master_Plan.md). The table below is an
honest status snapshot produced from a code-level audit. "Library only" means
the module exists and is unit-tested but is not called by the production
pipeline, worker, or API.

| Plan section | Capability | Status | Notes |
|---|---|---|---|
| SS 13.1 | `POST /documents` upload session + presigned POST to quarantine | **Partial** | Endpoint exists and works (E2E test passes) but accepts raw multipart bytes and writes directly to `validated/`. No upload-session abstraction, no presigned policy. |
| SS 13.2 | Async workflow: presigned POST -> quarantine -> `complete-upload` -> validated | **Missing** | No quarantine prefix, no `complete-upload` endpoint, no presigned policy. |
| SS 13.1 | `POST /documents/{id}/complete-upload` | **Missing** | Endpoint does not exist. |
| SS 13.1 / SS 4.1 FR-009 | `DELETE /documents/{id}` + retention policy | **Missing** | No DELETE endpoint; storage `delete()` primitives exist but are never called. |
| SS 13.1 | `GET /documents/{id}/runs` (standalone) | **Partial** | Runs are embedded in `GET /documents/{id}`; no dedicated list-runs route. |
| SS 13.1 / SS 4.1 FR-007 | `GET /runs/{id}/pages/{n}` | **Missing** | No per-page preview/metadata endpoint. |
| SS 13.1 / SS 4.4 FR-006 | `GET /runs/{id}/export` with `format=txt` producing plain text | **Partial** | `md` and `json` branches are correct; `txt` returns Markdown via `to_markdown(doc)`. A real plain-text renderer exists at `export/text.py` but is not wired into the endpoint. |
| SS 13.1 | `GET /runs/{id}/artifacts` without exposing internal keys | **Partial** | Response includes `object_key` (internal storage path). Plan says never expose internal filesystem paths. |
| SS 13.2 | SSE status streaming mounted in the app | **Partial** | `api/sse.py` is tested but not mounted in `app.py`. Dead code in the served application. |
| SS 13.4 | API-key auth enforced app-wide (401 unauthenticated) | **Partial** | `api/auth.py` is tested but not imported or mounted by `app.py`. `OPENDOC_API_KEY` has no effect. |
| SS 13.4 | Consistent error envelope `{code, message, request_id, details}` | **Partial** | Only the upload `ValidationError` path uses the envelope. 404/409/422 from other handlers return FastAPI's default `{"detail": ...}`. |
| SS 13.4 | Idempotency key for create/process | **Missing** | No `Idempotency-Key` header handling; repeated calls create duplicate documents/runs. |
| SS 13.4 | Pagination with documented cursor-vs-offset rationale | **Partial** | `limit`/`offset` present; no `total` / `has_more`; no stated rationale. |
| SS 4.1 FR-008 | Reprocess with a different pipeline configuration | **Partial** | `POST /process` hardcodes `default_pipeline_profile`; client cannot select a different config. |
| SS 7.2 / SS 10.2 Stage C | Hybrid routing merge rule (native spans in covered regions + OCR in uncovered, IoU dedup) | **Missing** | `pipeline.py` only branches `native` vs else; a `hybrid` decision falls into the OCR branch. |
| SS 10.2 Stage D | Preprocessing + persist transform metadata (deskew angle, render DPI) | **Partial** | `preprocessing/image.py` is tested but never called by the pipeline. `Page.deskew_angle_deg` is hardcoded `0.0`, `Page.render_dpi` is `None`. |
| SS 10.2 Stage D | Page image persistence (original + processed) | **Missing** | Rendered PNG bytes are passed to OCR and discarded. No image is written to the object store. |
| SS 10.2 Stage E | OCR model name/version + language recorded in `Processing.model_versions` | **Partial** | `model_versions` is always `{}`. |
| SS 10.2 Stage E | Layout classification actually adopted | **Partial** | Layout elements replace native only when `_same_text(elements, layout_elements)`; otherwise native wins, so classification is a no-op for most pages. |
| SS 10.2 Stage E | Table extraction robustness | **Partial** | Guarded by `try/except`; silently skipped if `pymupdf` lacks `find_tables`. |
| SS 10.2 Stage G | Quality warnings (LOW_TEXT_COVERAGE, OCR_LOW_CONFIDENCE, DUPLICATE_TEXT_SUSPECTED, READING_ORDER_AMBIGUOUS, TABLE_STRUCTURE_UNCERTAIN, UNSUPPORTED_LANGUAGE) | **Partial** | Only `EMPTY_PAGE` / `EMPTY_DOCUMENT` are emitted by the running pipeline. `run_extra_rules` (which implements several of these) is never called. |
| SS 10 MVP | PNG/JPEG input support end-to-end | **Partial** | Validation accepts PNG/JPEG; the pipeline forces PDF parsing and emits empty output. No image-to-PDF wrapping. |
| SS 10 | Language detection per page/document | **Partial** | Pipeline uses a one-line diacritic heuristic. The richer `lang/detect.py` module is tested but never imported. |
| SS 10 / SS 7.1 | KIE / field extraction wired into the pipeline | **Missing** | `extraction/kie.py` is tested but never invoked by the pipeline, API, or worker. |
| SS 10.2 Stage E | Provenance: per-element source engine + model version | **Partial** | Per-element `Provenance` is set, but `Processing.model_versions` is always empty and transform metadata is not persisted. |
| SS 12.1 | `artifact_type` enum constrained to the plan's 9 values | **Partial** | Column is `String(64)`; no Python/SQL enum constraint. |
| SS 12.2 | Migrations module invoked at startup | **Partial** | `ensure_schema` is tested but `init_db()` (which only runs `create_all`) is what production calls. `MIGRATIONS` list is empty. |
| SS 12.2 | Indexes on `created_at` columns | **Partial** | `created_at` on all six tables lacks `index=True`. |
| SS 12.2 | `rebuild-index` CLI command | **Missing** | Command does not exist. |
| SS 17.3 | Parser sandboxing mandatory (child process, cgroup/RLIMIT, seccomp, no network, read-only rootfs) | **Partial** | `security/sandbox.run_with_limits` is tested but never called. Worker runs `run_pipeline` in-process. No seccomp, no network isolation, no read-only rootfs, no per-job process recycle. |
| SS 17.3 | Poison-message detection by `(run_id, sha256)` | **Missing** | Only per-run attempt count is tracked. |
| SS 17.4 | Multi-tenant authorization (auth enforced, audit events, role matrix, signed URLs) | **Partial** | Workspace is resolved from `X-Workspace` header with no authentication. No audit events for download/export/delete. No role matrix. No signed URLs. |
| SS 17.6 | Compose fail-fast on default credentials | **Missing** | `POSTGRES_PASSWORD` defaults to `changeme`; no validation rejects empty/default secrets. |
| SS 17.6 | Encryption in transit / at rest | **Missing** | Stack is plaintext end-to-end. |
| SS 17.3 | Worker Docker isolation (read-only fs, CPU/memory/time limits) | **Partial** | Worker runs non-root; no `read_only`, `mem_limit`, `cpus`, `pids_limit` in compose. |
| SS 17.2 | Rate limit and storage quota per workspace | **Missing** | Any client can upload unlimited documents. |
| SS 17.2 | Dependency security scanning, SBOM, secret scan | **Missing** | No gitleaks/trufflehog, no SBOM generation. |
| SS 14.1 | Model strategy by maturity (registry, version pinning, benchmarks) | **Missing** | No model registry, no version pinning in code, no benchmark results persisted. |
| SS 14.2 | Model registry metadata (card URL, checksum, license, benchmarks) | **Missing** | Engine adapters have minimal hardcoded version strings only. |
| SS 14.3 | Confidence calibration (Brier score, reliability diagram) | **Partial** | `Confidence` schema exists; `calibrated` is always `False`; no calibration logic. |
| SS 14.4 | LLM extraction strategy (JSON Schema output, evidence, no hallucination) | **Missing** | KIE is purely regex-based. No LLM integration. |
| SS 15.3 | Benchmark runner + saved reports | **Partial** | Runner works when invoked manually; no report saved to the repo; `Makefile` target points at the wrong module. |
| SS 15.4 | Golden dataset (50-100 samples, bboxes, reading order, tables) | **Partial** | 10 synthetic samples with `ground_truth_text` and `ground_truth_fields` only. |
| SS 15.5 | Error analysis storage + failure taxonomy | **Missing** | Reports do not store engine versions, dataset version, runtime/memory, or failure taxonomy. |
| SS 15.6 | Fair model comparison (hardware info, cold/warm, pinned versions) | **Partial** | Version pinning is in comments only; no hardware info recorded; no cold/warm separation. |
| SS 16.2 | Reference dataset integration (FUNSD, SROIE, CORD, DocVQA, PubLayNet, PubTables-1M, OmniDocBench) | **Missing** | Only mentioned in README as suggestions. |
| SS 16.3 | Vietnamese-first corpus (balanced, varied conditions, forms) | **Partial** | 10 synthetic digital PDFs; no scans, no varied conditions, no forms. |
| SS 16.4 | Annotation guidelines + double-annotation protocol | **Missing** | No guidelines document, no coordinate convention documented, no double-annotation protocol. |
| SS -- | At least one OCR engine actually run on real documents | **Missing** | No OCR engine is installed; none has been executed. |
| SS 18.1 | Retry / idempotency integration tests | **Partial** | `requeue_stale` and max-attempts logic exist but have no pytest coverage. |
| SS 18.2 | Golden-file regression tests | **Missing** | No canonical-JSON diff tests. |
| SS 19.1 | Structured logs wired into api/worker | **Partial** | `observability/logging.py` is tested but neither `api/app.py` nor `workers/worker.py` call it. |
| SS 19.2 | Worker metrics exposed | **Partial** | `WorkerMetrics` is tested but the worker loop never records, and there is no `/metrics` HTTP endpoint. |
| SS 19.2 | API / queue metrics exposure | **Missing** | No `/metrics` endpoint; no queue-depth / dead-letter counters (worker polls SQLite directly; no RabbitMQ). |
| SS 19.3 | Distributed tracing (OpenTelemetry) | **Missing** | No tracing dependency, no span creation. |
| SS 19.4 | Full error taxonomy (14 codes) | **Partial** | ~5 of 14 codes are emitted; worker falls back to `type(exc).__name__.upper()` for unclassified errors. |
| SS 20.5 | Backup/restore/DR documentation (RPO/RTO, runbook, restore drill) | **Missing** | No runbook, no RPO/RTO, no restore procedure. |
| SS 25.1 / SS 8.6 | `THIRD_PARTY_NOTICES.md` | **Missing** | File does not exist. |
| SS 25.1 / SS 8.6 | Disclose PyMuPDF AGPL-3.0 obligation | **Missing** | PyMuPDF is the primary PDF engine; no AGPL mention outside the plan text. |
| SS 25.1 | `CONTRIBUTING.md` at repository root | **Partial** | Content exists at `docs/guides/contributing.md`; no root-level file. |
| SS 25.1 | `CODE_OF_CONDUCT.md` | **Missing** | File does not exist. |
| SS 25.1 | `SECURITY.md` | **Missing** | File does not exist. |
| SS 25.1 | GitHub issue templates under `.github/ISSUE_TEMPLATE/` | **Missing** | Only `.github/workflows/ci.yml` exists. |
| SS 25.1 | `.github/PULL_REQUEST_TEMPLATE.md` | **Missing** | File does not exist. |
| SS 25.1 | Release tags + `CHANGELOG.md` | **Missing** | No tags, no changelog. Version `0.1.0` is only in `pyproject.toml`. |
| SS 21 | Repository structure matches the plan tree | **Partial** | Plan calls for `apps/api` (NestJS) and `services/ai-worker`; the API is Python FastAPI and the worker is a Python module inside the `python/` package. |
| SS 21 | Subdirectory completeness (`tests/integration`, `tests/e2e`, `benchmarks/reports`, `datasets/annotation-guidelines`, `docs/architecture`, `docs/research-notes`) | **Partial** | `tests/integration` and `tests/e2e` are files not directories; `benchmarks/reports` does not exist; `datasets/annotation-guidelines`, `docs/architecture`, `docs/research-notes` are empty or missing. |
| SS 25.1 | CI installs all runtime deps from `pyproject.toml` | **Partial** | CI installs `fastapi`/`sqlalchemy`/etc. ad-hoc because they are not declared in `pyproject.toml`. `pip install opendoc-ai` cannot run the API/worker without manual extra installs. |
| SS 25.2 | Issue-label taxonomy codified | **Missing** | No `.github/labels.yml` or equivalent. |

---

## Roadmap

| Slice | Goal |
|---|---|
| Wire the library modules | Call layout classification, table extraction, KIE, preprocessing, `run_extra_rules`, and `lang/detect` from `run_pipeline`; persist results into the canonical schema. |
| Image ingestion | Parse PNG/JPEG uploads end to end (currently validated but not processed). |
| Mount optional routers | Enable SSE (`api/sse.py`) and API-key auth (`api/auth.py`) in the app; enforce the error envelope app-wide. |
| Quarantine workflow | Implement presigned POST to `quarantine/`, `complete-upload` validation, move to `validated/`. |
| OCR hardening | Install at least one OCR engine, run it on real documents, save benchmark reports to `benchmarks/reports/`, confidence calibration. |
| UI completion | Document detail route, real page-image overlay, export buttons; finish the scaffold. |
| Scale-out | Postgres + a real queue (replace `claim_next_run` polling), S3 storage in production. |
| Production hardening | Auth, rate limits, observability/metrics endpoints, migration tooling, sandboxing, TLS, secret rotation. |
| Governance | `THIRD_PARTY_NOTICES.md` (disclosing PyMuPDF AGPL-3.0), `CODE_OF_CONDUCT.md`, `SECURITY.md`, issue/PR templates, `CHANGELOG.md`, release tags. |

See [`OpenDoc_AI_Master_Plan.md`](OpenDoc_AI_Master_Plan.md) for the full blueprint.

---

## License

See [`LICENSE`](LICENSE) (Apache License 2.0).

**Note on PyMuPDF.** The primary PDF engine, PyMuPDF, is licensed AGPL-3.0
(copyleft). Distributing this package under a non-AGPL license without
addressing that obligation is a compliance risk. A proper `THIRD_PARTY_NOTICES.md`
listing PyMuPDF and its license is planned but not yet present.
