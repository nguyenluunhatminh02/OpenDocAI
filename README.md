# OpenDoc AI

Self-hosted **Document Intelligence Engine**: turn documents into structured,
traceable, machine-readable output. The stack is a Python core (PDF parsing,
routing, optional OCR, quality checks, exports), a FastAPI control plane, a
background worker, a Next.js review UI scaffold, and a Docker Compose topology.

> **Status: working vertical slice.** Native PDF text extraction and the full
> async job path (upload → queue → worker → artifacts → export) work end to
> end. Scanned-document OCR is wired but depends on an optional engine being
> installed. Layout classification, table extraction, and rule-based KIE exist
> as library modules but are **not yet called by the default pipeline** (see
> [Roadmap](#roadmap)). The UI is a scaffold, not a finished product.

---

## What actually works today

| Area | State | Notes |
|---|---|---|
| Upload validation | Works | PDF/PNG/JPEG magic-byte check, size/page limits, sha256, password-protected PDFs rejected |
| Native PDF extraction | Works | PyMuPDF text layer → canonical elements with bboxes |
| Per-page routing | Works | Native vs OCR/hybrid heuristic incl. invisible pre-baked OCR-layer detection |
| OCR | Optional | Tesseract or PaddleOCR if installed; otherwise a warning and native fallback |
| Canonical JSON (v1.0) | Works | Pydantic models, provenance, warnings, quality metrics |
| Exports | Works | Markdown, plain text, HTML, JSON, table HTML/CSV, RAG chunks |
| Async jobs | Works | FastAPI → DB queue → worker loop → object store artifacts |
| Quality checks | Works | succeeded / review_required / failed + warning codes |
| Storage | Works | Local filesystem store; S3-compatible store is optional (boto3-guarded) |
| Database | Works | SQLite by default; SQLAlchemy models + migrations module |
| CLI | Works | `parse`, `batch`, `validate`, `info` |
| Next.js UI | Scaffold | Upload + document list + run detail page (status, bbox overlay, table review) |
| Layout / tables / KIE | Library only | Modules exist and are unit-tested, not wired into `run_pipeline` yet |
| SSE live status | Library only | `opendoc_ai.api.sse.router`; include it in the app to mount `/runs/{id}/events` |
| API-key auth | Library only | `opendoc_ai.api.auth` dependency + middleware; not enabled by default |

**Honest limits:** the processing pipeline currently opens input as PDF. PNG/JPEG
uploads pass validation but are not parsed end to end yet. There is no LLM in the
default path; `OPENDOC_LLM_PROVIDER` is opt-in and unused unless set.

---

## Architecture

```text
                         ┌──────────────────────────────┐
                         │        Next.js UI            │
                         │  apps/web (App Router, R18)  │
                         │  upload · list · run detail  │
                         └──────────────┬───────────────┘
                                        │ HTTP (NEXT_PUBLIC_API_BASE)
                                        ▼
   ┌──────────────────────────────────────────────────────────────┐
   │                  FastAPI control plane                        │
   │  python/opendoc_ai/api/app.py                                 │
   │  /documents · /runs/{id} · /export · /artifacts · /review     │
   │  (optional: api/sse.py status stream, api/auth.py API key)    │
   └───────────────┬─────────────────────────────┬────────────────┘
                   │ SQLAlchemy                  │ ObjectStore
                   ▼                             ▼
        ┌────────────────────┐        ┌───────────────────────────┐
        │  Database          │        │  Object storage           │
        │  SQLite (default)  │        │  LocalObjectStore (data/) │
        │  or Postgres       │        │  or S3ObjectStore (opt.)  │
        │  workspaces, docs, │        └───────────────────────────┘
        │  versions, runs,   │
        │  artifacts, review │
        └─────────┬──────────┘
                  │ claims queued runs
                  ▼
   ┌──────────────────────────────────────────────────────────────┐
   │                 Background worker                             │
   │  python -m opendoc_ai.workers.worker                          │
   │  claim → run_pipeline → write artifacts → update run state    │
   └───────────────┬──────────────────────────────────────────────┘
                   ▼
   ┌──────────────────────────────────────────────────────────────┐
   │                    Pipeline (pipeline.py)                     │
   │  load bytes → per-page route → native parse / OCR → quality   │
   │  → canonical JSON + manifest + markdown artifacts             │
   │                                                               │
   │  engines/:  native_pdf, docling (opt.), ocr/{tesseract,paddle}│
   │  supporting modules (library, not all wired): layout, tables, │
   │  extraction (KIE/evidence), lang, preprocessing, security     │
   └──────────────────────────────────────────────────────────────┘
```

**Layering rule:** the domain never imports a vendor SDK directly. Engines live
under `engines/`, storage under `storage/`, and each adapter inverts its own
page transforms before writing a bbox.

---

## Quickstart (local, no Docker)

Requires **Python 3.12** and (for the UI) **Node 20**.

### 1. Python environment

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -U pip
pip install -e ".[dev]"

# The API/worker additionally need these (the minimal pyproject only pins
# pydantic + pymupdf):
pip install fastapi uvicorn "python-multipart" sqlalchemy pydantic-settings
```

Alternatively: `make install` creates the venv and installs the package + dev deps.

### 2. Run the API

```bash
export PYTHONPATH=$PWD/python
uvicorn opendoc_ai.api.app:app --host 127.0.0.1 --port 8000 --reload
# or: make run-api
```

Health check: `curl http://127.0.0.1:8000/healthz` → `{"status":"ok"}`.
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

opendoc info  tests/fixtures/simple.pdf
opendoc parse tests/fixtures/simple.pdf --json /tmp/out.json --md /tmp/out.md
opendoc batch ./pdfs --out ./out
opendoc validate tests/fixtures/simple.pdf
```

> The CLI runs `NativePdfEngine` directly (no OCR/routing). The API + worker run
> the full `run_pipeline` (routing + optional OCR).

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

Build paths, image tags, and Dockerfile names are overridable via `.env`
(`OPENDOC_API_DOCKERFILE`, `OPENDOC_WEB_DOCKERFILE`, …). **Check the web
service before relying on compose:** by default it builds with
`context: ./apps/web` and `dockerfile: Dockerfile`, but the repository ships
`infra/docker/Dockerfile.web` (which expects the **repo root** as build
context). Point `OPENDOC_WEB_DOCKERFILE` at it and build with the root context
(e.g. `docker build -f infra/docker/Dockerfile.web .`), or add an
`apps/web/Dockerfile`, so the `web` service resolves.

---

## API endpoints

All document/run routes are workspace-scoped via the `X-Workspace` header
(default `default`). Uploads return `202` and are processed asynchronously.

| Method | Path | Purpose | Success |
|---|---|---|---|
| GET | `/healthz` | Liveness probe | `200 {"status":"ok"}` |
| POST | `/api/v1/documents` | Upload a file (multipart `file`) | `202` → `processing_run_id`, `document_id`, `status_url` |
| GET | `/api/v1/documents` | List documents (`limit`, `offset`) | `200` items page |
| GET | `/api/v1/documents/{id}` | Document detail + its runs | `200`; `404` if missing |
| POST | `/api/v1/documents/{id}/process` | Queue a re-process of the latest version | `202` → `processing_run_id` |
| GET | `/api/v1/runs/{id}` | Run status + page progress + error fields | `200`; `404` if missing |
| GET | `/api/v1/runs/{id}/result` | Raw canonical JSON result | `200`; `409` if not ready |
| GET | `/api/v1/runs/{id}/export` | Export (`?format=md\|markdown\|json\|txt`) | `200`; `409` if not ready |
| GET | `/api/v1/runs/{id}/artifacts` | List artifact keys + MIME types | `200` |
| POST | `/api/v1/runs/{id}/review` | Record a review event (before/after JSON) | `200` → `review_event_id` |

**Available but not mounted by default**

- `GET /api/v1/runs/{id}/events` — Server-Sent Events status stream
  (`opendoc_ai.api.sse.router`). To enable:
  ```python
  from opendoc_ai.api.app import app
  from opendoc_ai.api.sse import router as sse_router
  app.include_router(sse_router)
  ```
- `opendoc_ai.api.auth` — `require_api_key` dependency and `ApiKeyMiddleware`.
  Setting `OPENDOC_API_KEY` requires `X-API-Key` on every request.

Error bodies are `{code, message, request_id, details}` with codes mapped to
HTTP status (`FILE_TOO_LARGE`→413, `UNSUPPORTED_FORMAT`→415, `INVALID_FILE` /
`PASSWORD_PROTECTED` / `PAGE_LIMIT_EXCEEDED`→422).

Run lifecycle: `queued → processing → succeeded | review_required | failed`
(retries up to `OPENDOC_WORKER_MAX_ATTEMPTS`; stale `processing` runs are
re-queued on worker restart).

---

## Canonical schema (v1.0)

Source of truth: [`python/opendoc_ai/schemas/document.py`](python/opendoc_ai/schemas/document.py).
`schema_version` is the **string** `"1.0"`, never an integer.

```text
CanonicalDocument
├── schema_version: str = "1.0"
├── document: DocumentMeta   { id, source_name, mime_type, sha256, page_count, languages[] }
├── processing: Processing   { processing_run_id, engine, engine_version,
│                              pipeline_profile, model_versions{}, started_at, completed_at }
├── pages: Page[]
│   ├── page_number, width, height
│   ├── bbox_reference = "crop_box"
│   ├── coordinate_space (default page_points_top_left)
│   ├── rendered_image_key, render_dpi
│   ├── applied_rotation_deg, deskew_angle_deg
│   └── elements: Element[]
│       ├── id, type (ElementType enum), text, reading_order
│       ├── bbox { x0, y0, x1, y1, coordinate_space, origin }
│       ├── confidence { value, kind, calibrated }
│       ├── provenance { engine, model, page_number, source_region_id }
│       ├── parent_id, children[], attributes{}
│       └── table fields: row_count, column_count, cells[TableCell],
│                         header_rows[], structure_status, html_artifact
├── warnings: Warning[]      { code, message, page_number }
└── artifacts: Artifact[]    { artifact_type, object_key, mime_type, size_bytes, checksum }
```

`ElementType`: `title, section_heading, paragraph, list, list_item, table,
table_row, table_cell, figure, image, caption, formula, header, footer,
footnote, page_number, key_value, unknown`.

Quality status is `succeeded`, `review_required`, or `failed`. Warning codes
include `EMPTY_PAGE`, `EMPTY_DOCUMENT`, `LOW_TEXT_COVERAGE`,
`OCR_LOW_CONFIDENCE`, `DUPLICATE_TEXT_SUSPECTED`, `READING_ORDER_AMBIGUOUS`,
`OCR_UNAVAILABLE`, `OCR_FAILED`.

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
| `OPENDOC_S3_*` | unset | Switch to S3-compatible storage |
| `OPENDOC_LLM_PROVIDER` / `OPENDOC_LLM_API_KEY` | unset | Opt-in, unused by default |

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

The suite has ~30 test modules / 240+ test cases covering schema contracts,
upload validation, routing, quality rules, exports, KIE, evidence, metrics,
sandbox, storage, SSE, API e2e, and the Dockerfiles. CI
([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs pytest on Python
3.12 and a Next.js typecheck on Node 20.

---

## Project layout

```text
python/opendoc_ai/
├── schemas/         # canonical document contract (Pydantic v1.0)
├── pipeline.py      # load → route → parse/OCR → quality → artifacts
├── engines/         # native_pdf, docling (opt.), ocr/{tesseract, paddle}, render
├── ingestion/       # upload validation (magic bytes, limits)
├── routing/         # native vs OCR/hybrid page decision
├── layout/          # heuristic block classifier (library)
├── tables/          # page.find_tables() wrapper (library)
├── extraction/      # rule-based KIE + evidence linking (library)
├── preprocessing/   # grayscale/denoise/deskew/threshold, cv2-guarded
├── quality/         # quality checks + extra rules
├── export/          # markdown, text, html, json, tables, chunks
├── lang/            # heuristic vi/en detection
├── security/        # process sandbox + object-key validation
├── observability/   # one-line JSON logging with redaction
├── eval/            # CER/WER/field/table metrics + benchmark runner
├── db/              # SQLAlchemy models, repository, migrations, session
├── storage/         # LocalObjectStore, S3ObjectStore (boto3-guarded)
├── workers/         # worker loop + in-process metrics
├── api/             # FastAPI app, SSE router, API-key auth
└── cli.py           # opendoc parse|batch|validate|info

apps/web/            # Next.js 14 + React 18 + Tailwind UI scaffold
packages/contracts/  # openapi.yaml (control-plane API contract)
infra/docker/        # Dockerfile.api, Dockerfile.worker, Dockerfile.web
tests/               # pytest suite + deterministic PDF fixtures
docs/                # decisions (ADR), learning log, error log
docker-compose.yml   # api + worker + web (+ optional postgres/s3)
```

---

## Roadmap

| Slice | Goal |
|---|---|
| Wire the library modules | Call layout classification, table extraction, and KIE from `run_pipeline`; persist results into the canonical schema |
| Image ingestion | Parse PNG/JPEG uploads end to end (currently validated but not processed) |
| OCR hardening | Vietnamese OCR benchmarks (CER/WER on `datasets/`), confidence calibration |
| Mount optional routers | Enable SSE (`api/sse.py`) and API-key auth (`api/auth.py`) in the app |
| UI completion | Document detail route, real page-image overlay, export buttons; finish the scaffold |
| Scale-out | Postgres + a real queue (replace `claim_next_run` polling), S3 storage in production |
| Production hardening | Auth, rate limits, observability/metrics endpoints, migration tooling |

See [`OpenDoc_AI_Master_Plan.md`](OpenDoc_AI_Master_Plan.md) for the full blueprint.

---

## License

See the repository for license terms.
