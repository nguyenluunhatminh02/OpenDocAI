# OpenDoc AI

Self-hosted **Document Intelligence Engine**: turn PDFs and images into
structured, traceable, machine-readable output. Python core (parsing, routing,
OCR, layout, tables, quality, exports) + FastAPI control plane + background
worker + Next.js review UI + Docker Compose.

> **Status: working MVP, measured.** The full async path
> (upload → quarantine → validate → queue → worker → artifacts → export) runs
> end to end, verified in Docker. OCR has been **run and benchmarked on
> Vietnamese documents** (PaddleOCR CER 7.8%, EasyOCR 14.7% on the synthetic
> corpus — see [`benchmarks/reports/ocr-vi-benchmark-2026-12-04.md`](benchmarks/reports/ocr-vi-benchmark-2026-12-04.md)).
> PostgreSQL has been exercised live, not just compiled. **473 tests pass, 1 skipped.**
> The Next.js UI builds and was verified rendering live API data.
> Not production-hardened yet — see [Known gaps](#known-gaps-vs-master-plan).

---

## What works today

| Area | State | Notes |
|---|---|---|
| Upload validation | **Works** | Magic-byte check, size/page limits, SHA-256, decompression-bomb guard, password-protected PDFs rejected. |
| Quarantine → validated | **Works** | Uploads land under `quarantine/{ws}/{upload_id}/`, are validated, then promoted to `validated/...`; invalid files are deleted. §13.2 server-side half. |
| Two-step upload | **Works** | `POST /documents/upload-session` → `PUT /uploads/{id}` → `POST /uploads/{id}/complete` (DB-backed `upload_sessions` table, 15-min TTL; any API replica can serve PUT/complete). |
| Presigned upload | **Opt-in** | `OPENDOC_PRESIGN_ENABLED=true` adds `presign_upload()` output to the session response (local = API-relative URL; S3 = real signed PUT). Off by default. |
| Native PDF extraction | **Works** | PyMuPDF text layer → canonical elements with rotation-corrected bboxes. |
| Per-page routing | **Works** | Native vs OCR/hybrid; detects invisible pre-baked OCR layers (Tr 3 / OCR fonts). |
| OCR | **Works (measured)** | PaddleOCR (default, Vietnamese) / EasyOCR / Tesseract / RapidOCR, all import-guarded. Benchmark on 10 synthetic vi docs: PaddleOCR CER 7.8%, WER 33.4%; EasyOCR CER 14.7%, WER 20.3%. |
| PNG/JPEG input | **Works** | Wrapped into a one-page PDF at 72 DPI so the OCR path handles them; `mime_type` preserved. |
| Layout classification | **Wired, guarded** | Adopted only when it preserves native text exactly (never loses content). |
| Table extraction | **Wired, guarded** | `page.find_tables()` additive elements; failures never break a run. |
| Language detection | **Wired** | Per-page detection attaches `attributes.language`; original text untouched. |
| Preprocessing | **Wired when OpenCV present** | Deskew + denoise before OCR; `deskew_angle_deg` recorded; first-order inverse documented. |
| KIE | **Opt-in** | `OPENDOC_EXTRACT_SCHEMA` enables regex extraction artifact; default off. |
| Quality checks | **Works** | `succeeded` / `review_required` / `failed`; extra rules (duplicate text, reading-order ambiguity, low confidence) wired. |
| Confidence calibration | **Library** | `eval/calibration.py`: Brier, reliability bins, ECE, Platt scaling (pure Python). Not called from the pipeline yet. |
| Model registry | **Library** | `eval/registry.py`: JSON registry under `data/model_registry.json` with seeded engines + licenses. Not exposed via API. |
| Datasets & licenses | **Present** | Synthetic samples + `datasets/scan_samples/` (10 degraded PNGs); `THIRD_PARTY_DATASETS.md` provenance for every `datasets/` dir; CORD/SROIE 20-row reference subsets (CC-BY-4.0 / MIT). |
| Scan OCR benchmark | **Measured** | `benchmarks/run_scan_benchmark.py` + dated reports under `benchmarks/reports/` (PaddleOCR mean CER 8.26% / WER 36.49% on synthetic scans). |
| Canonical JSON v1.0 | **Works** | Pydantic v2 contract, provenance, warnings, metrics. |
| Exports | **Works** | Markdown, JSON, plain text, HTML, table HTML/CSV, RAG chunks. |
| Async jobs | **Works** | DB queue, at-least-once, `requeue_stale`, dead-letter semantics, poison detection. |
| Sandboxed parsing | **Works** | Worker runs the pipeline via `run_with_limits` (RLIMIT memory/CPU, wall-clock timeout, hard kill). |
| Storage | **Works** | Local filesystem default; S3-compatible store boto3-guarded. |
| Database | **Works** | SQLite default; PostgreSQL verified with a live round-trip test (set `OPENDOC_TEST_PG_URL`). |
| Auth | **Conditional** | Enforced only when `OPENDOC_API_KEY` is set: `ApiKeyMiddleware` mounts and requires `X-API-Key`. When unset, the API is open (local/self-host mode). |
| Rate limiting / quota | **Opt-in** | `OPENDOC_RATE_LIMIT_ENABLED=true` installs middleware + storage quota. Per-workspace helpers: `OPENDOC_RATE_LIMIT_RPM` (sliding 60s window → 429 `RATE_LIMITED`) and `OPENDOC_QUOTA_BYTES_PER_WORKSPACE` (upload path → 507 `STORAGE_QUOTA_EXCEEDED`). Both off by default (`None`). |
| Idempotency | **Works** | `Idempotency-Key` on upload/reprocess: in-process cache + durable `IdempotencyStore` under `system/idempotency/` (`OPENDOC_IDEMPOTENCY_TTL_SECONDS`, default 24h). |
| TLS helpers | **Opt-in** | `OPENDOC_TLS_CERTFILE` + `OPENDOC_TLS_KEYFILE` → `api/tls.build_ssl_kwargs()` / `app.ssl_kwargs()` for uvicorn; generate dev certs with `scripts/gen_dev_certs.py`. Plain `opendoc_ai.api.app:app` entrypoint unchanged. |
| Queue (RabbitMQ) | **Opt-in** | `queue/rabbitmq.py` (pika, import-guarded). When `OPENDOC_RABBITMQ_URL` is set the worker prefers MQ consume and falls back to the DB claim path on any failure. Off by default (DB queue, ADR-002/006). |
| At-rest encryption | **Opt-in** | `security/encrypt.py` AES-256-GCM when `OPENDOC_ENCRYPTION_KEY` is set; `storage/factory.get_store()` wraps the store in `EncryptedObjectStore`, and both the API (`_store()`) and the worker use `get_store()`. |
| Secrets | **Works** | `security/secrets.py`: `OPENDOC_SECRET_*` env or Docker `*_FILE` paths; `require_secret` / `redact`. No default secrets. |
| Audit log | **On by default** | Identifiers only (never content); disable with `OPENDOC_AUDIT_ENABLED=false`. |
| SSE live status | **Mounted** | `GET /api/v1/runs/{id}/events` streams `text/event-stream` until terminal. |
| CORS | **On by default** | `CORSMiddleware` registered outermost (preflights skip API-key auth). Origins from `OPENDOC_CORS_ORIGINS` (comma-separated, default `http://localhost:3000`); exact match, no wildcards, credentials off. |
| Structured logging | **Wired** | JSON lines, redaction of secret-looking fields, no raw document content. |
| Worker metrics | **Works** | Counters + duration percentiles in-process; `workers/prometheus_export.py` renders Prometheus text (`opendoc_worker_*`, optional queue depth) for `/metrics`. |
| CLI | **Works** | `opendoc parse / batch / validate / info`. |
| Docker | **Verified** | `docker build` succeeds; api+worker share `/data`; upload → poll → `succeeded` smoke-tested. |
| Next.js UI | **Works (scaffold)** | Upload, document list, document detail, run detail with bbox overlay + table review; verified against a live API. |
| OSS governance | **Present** | Apache-2.0 `LICENSE`, `THIRD_PARTY_NOTICES.md` (PyMuPDF AGPL-3.0 disclosed), CONTRIBUTING, CODE_OF_CONDUCT, SECURITY, issue/PR templates, Dependabot, SBOM + secret-scan CI. |
| Ops docs | **Present** | RPO/RTO, backup/restore runbooks, restore-drill checklist, storage reconcile — `docs/operations/`. |

**Honest limits.** OCR quality is measured on synthetic renders (clean + a
degraded `datasets/scan_samples/` set — synthetic noise/skew/JPEG, not physical
scanners); multi-column real-world scans will still be worse. Two-step upload
works, but local “presigned” URLs still route through the API (only S3 issues a
true signed PUT). There is no LLM in the default path; KIE is regex-based. The
queue defaults to the database (ADR-002/006); RabbitMQ is opt-in via
`OPENDOC_RABBITMQ_URL`. TLS, at-rest encryption, quota, and rate limits are
feature-flagged **off by default**. Model registry and confidence calibration
modules exist under `eval/` but are not exposed via API yet.

---

## Architecture

```text
                         +--------------------------------------+
                         |        Next.js UI (apps/web)         |
                         |  upload / list / detail / run view   |
                         +------------------+-------------------+
                                            | HTTP (NEXT_PUBLIC_API_BASE)
                                            v
   +--------------------------------------------------------------------+
   |                     FastAPI control plane                           |
   |  /documents · /runs/{id} · /export · /artifacts · /review · /events |
   |  optional: API-key auth · CORS · rate limit · audit · metrics      |
   +----------------+------------------------------+--------------------+
                    | SQLAlchemy                   | ObjectStore
                    v                              v
         +---------------------+        +-------------------------------+
         | Database            |        | Object storage                |
         | SQLite / Postgres   |        | local data/objects            |
         | workspaces, docs,   |        | quarantine/ -> validated/     |
         | versions, runs,     |        | runs/{run_id}/artifacts       |
         | artifacts, reviews  |        +-------------------------------+
         +----------+----------+
                    | claims queued runs
                    v
   +--------------------------------------------------------------------+
   | Background worker (sandboxed child process)                        |
   | claim -> run_pipeline -> write artifacts -> update run state       |
   +----------------+---------------------------------------------------+
                    v
   +--------------------------------------------------------------------+
   | Pipeline                                                           |
   | load bytes -> route per page -> native / OCR / hybrid -> layout    |
   | -> tables -> language -> quality rules -> exports -> artifacts     |
   +--------------------------------------------------------------------+
```

**Layering rule:** the domain never imports a vendor SDK directly. Engines live
under `engines/`, storage under `storage/`, and every adapter inverts its own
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

# OCR (optional but recommended for scanned documents):
pip install -e ".[ocr-easy]"     # EasyOCR: fast, good word boundaries
pip install paddlepaddle paddleocr   # PaddleOCR: best Vietnamese CER (default)
```

### 2. Run the API

```bash
export PYTHONPATH=$PWD/python
uvicorn opendoc_ai.api.app:app --host 127.0.0.1 --port 8000
# or: make run-api
```

Health: `curl http://127.0.0.1:8000/healthz` → `{"status":"ok"}`.

### 3. Run the worker (separate terminal)

```bash
. .venv/bin/activate
export PYTHONPATH=$PWD/python
python -m opendoc_ai.workers.worker
# or: make run-worker
```

Without the worker, uploads stay `queued`.

### 4. Run the web UI (separate terminal)

```bash
cd apps/web
npm install
NEXT_PUBLIC_API_BASE=http://localhost:8000 npm run dev
```

Open http://localhost:3000.

### 5. Or use the CLI

```bash
. .venv/bin/activate
export PYTHONPATH=$PWD/python
opendoc info tests/fixtures/simple.pdf
opendoc parse tests/fixtures/simple.pdf --json /tmp/out.json --md /tmp/out.md
opendoc batch ./pdfs --out ./out
opendoc validate tests/fixtures/simple.pdf
```

> The CLI runs `NativePdfEngine` directly (no routing/OCR). The API + worker run
> the full `run_pipeline`.

---

## Docker Compose

```bash
cp .env.example .env          # every value has a safe default
mkdir -p data                 # containers run as uid 10001 — host ./data must be writable by it:
                              #   sudo chown -R 10001:10001 data   (or chmod -R a+rwX data)
docker compose up --build     # api :8000, web :3000, SQLite under ./data
```

Optional profiles:

```bash
docker compose --profile postgres up --build   # then set OPENDOC_DATABASE_URL
docker compose --profile s3 up --build         # SeaweedFS (not MinIO), then set OPENDOC_S3_*
```

Images build from `infra/docker/Dockerfile.{api,worker,web}`. The API image sets
`OPENDOC_DATA_DIR=/data` and an absolute SQLite URL so `api` and `worker`
containers sharing a `/data` volume use the same database.

**Host `./data` ownership:** containers run as uid/gid `10001` (`opendoc`).
Compose bind-mounts host `./data` and does **not** chmod/chown it — fix
ownership once before the first start (`sudo chown -R 10001:10001 data`), or
the API/worker will fail to write SQLite and object files.

**TLS:** set both `OPENDOC_TLS_CERTFILE` and `OPENDOC_TLS_KEYFILE` (paths
inside the container) and the API entrypoint appends
`--ssl-certfile/--ssl-keyfile` to uvicorn.

---

## API endpoints

All document/run routes are workspace-scoped via `X-Workspace` (default
`default`). When `OPENDOC_API_KEY` is set, every request also needs `X-API-Key`.

| Method | Path | Purpose | Success |
|---|---|---|---|
| GET | `/healthz` | Liveness | `200 {"status":"ok"}` |
| POST | `/api/v1/documents` | Upload (multipart `file`; optional `Idempotency-Key`) | `202` → run/document ids |
| GET | `/api/v1/documents` | List (`limit`, `offset`, `total`, `has_more`) | `200` |
| GET | `/api/v1/documents/{id}` | Detail + runs | `200`; `404` |
| DELETE | `/api/v1/documents/{id}` | Soft delete (workspace-scoped) | `200`; `404` |
| GET | `/api/v1/documents/{id}/runs` | List runs | `200`; `404` |
| POST | `/api/v1/documents/{id}/process` | Queue a new run | `202` |
| GET | `/api/v1/runs/{id}` | Status, stage, progress, error | `200`; `404` |
| GET | `/api/v1/runs/{id}/result` | Canonical JSON | `200`; `409` not ready |
| GET | `/api/v1/runs/{id}/pages/{n}` | One page from the canonical artifact | `200`; `404`/`409` |
| GET | `/api/v1/runs/{id}/export` | `?format=md\|json\|txt` | `200`; `409` |
| GET | `/api/v1/runs/{id}/artifacts` | Artifact list | `200` |
| POST | `/api/v1/runs/{id}/review` | Record before/after correction | `200` |
| GET | `/api/v1/runs/{id}/events` | SSE status stream | `200 text/event-stream` |

Error envelope: `{code, message, request_id, details}` on all handled errors
(validation, HTTP, and unexpected exceptions).

Run lifecycle: `queued → processing → succeeded | review_required | failed`
(retries up to `OPENDOC_WORKER_MAX_ATTEMPTS`; stale `processing` runs re-queued
on worker restart; poison messages stopped after repeated identical failures).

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
|   +-- bbox_reference = "crop_box", coordinate_space
|   +-- rendered_image_key, render_dpi
|   +-- applied_rotation_deg, deskew_angle_deg
|   +-- elements: Element[]
|       +-- id, type, text, reading_order
|       +-- bbox { x0, y0, x1, y1, coordinate_space, origin }
|       +-- confidence { value, kind, calibrated }
|       +-- provenance { engine, model, page_number, source_region_id }
|       +-- parent_id, children[], attributes{}
|       +-- table: row_count, column_count, cells[], header_rows[],
|                 structure_status, html_artifact
+-- warnings: Warning[]      { code, message, page_number }
+-- artifacts: Artifact[]    { artifact_type, object_key, mime_type, size_bytes, checksum }
```

`ElementType`: `title, section_heading, paragraph, list, list_item, table,
table_row, table_cell, figure, image, caption, formula, header, footer,
footnote, page_number, key_value, unknown`.

---

## Coordinate rules (enforced in code)

1. **One frame.** CropBox-relative points, origin **top-left**, y growing
   **down**. `Page.width` / `Page.height` are the **rotated** CropBox
   dimensions, so a normalized bbox always denormalizes with them.
2. **One field name.** Every bbox carries `coordinate_space`
   (`normalized_0_1` or `page_points_top_left`) and `origin` (`top_left`).
3. **Adapters invert transforms.** Render scale, rotation, deskew, and CropBox
   offset are undone inside the adapter *before* writing a bbox. Raw boxes, if
   kept, go in `attributes.raw_bbox`.
4. **Rotation proof.** PyMuPDF returns text bboxes in the unrotated frame;
   `page.rect` is the rotated CropBox. The pipeline multiplies by
   `page.rotation_matrix`, then divides by `page.rect` size — regression-tested.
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
| `OPENDOC_RENDER_PAGE_IMAGES` | `false` | Persist rendered page PNGs as artifacts |
| `OPENDOC_WORKER_MAX_ATTEMPTS` | `3` | Retry budget |
| `OPENDOC_API_KEY` | unset | Enables `X-API-Key` auth when set (conditional; open when unset) |
| `OPENDOC_CORS_ORIGINS` | `http://localhost:3000` | Comma-separated exact-match origins for `CORSMiddleware` (no wildcards; credentials off) |
| `OPENDOC_RATE_LIMIT_ENABLED` | `false` | Install rate-limit + quota middleware |
| `OPENDOC_AUDIT_ENABLED` | `true` | Append-only audit of download/export/delete |
| `OPENDOC_S3_*` | unset | Switch to S3-compatible storage (requires `boto3`) |
| `OPENDOC_EXTRACT_SCHEMA` | unset | Enable regex KIE artifact |
| `OPENDOC_LLM_PROVIDER` / `_API_KEY` | unset | Opt-in, unused by default |

---

## Tests

```bash
. .venv/bin/activate
export PYTHONPATH=$PWD/python
python -m pytest -q
# or: make test
```

**473 passed, 1 skipped.** 45 test modules covering schema contracts, upload
validation, quarantine promotion, routing (incl. invisible OCR layers),
rotation inversion, layout, tables, KIE, language, preprocessing, quality rules,
all exports, metrics, sandbox, dead-letter/retry, migrations, SSE, auth,
rate limiting, tenant isolation, API e2e, Dockerfiles, compose, Makefile,
benchmark runner, and the sample manifest.

Live PostgreSQL test (disposable DB):

```bash
docker run -d --name opendoc_pg -e POSTGRES_USER=opendoc \
  -e POSTGRES_PASSWORD=opendoc_test_pw -e POSTGRES_DB=opendoc -p 15433:5432 postgres:16-alpine
OPENDOC_TEST_PG_URL="postgresql+psycopg://opendoc:opendoc_test_pw@localhost:15433/opendoc" \
  python -m pytest tests/test_postgres_optional.py -q
```

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs pytest on
Python 3.12 and a Next.js typecheck on Node 20; `secret-scan.yml` (gitleaks +
TruffleHog, SHA-pinned), `dependency-audit.yml`, and `sbom.yml` cover supply
chain.

---

## Benchmarks

`benchmarks/reports/` contains real, dated results:

- [`ocr-vi-benchmark-2026-12-04.md`](benchmarks/reports/ocr-vi-benchmark-2026-12-04.md)
  — PaddleOCR vs EasyOCR on 10 synthetic Vietnamese documents (CER/WER per
  sample, timings, methodology, limitations).

Reproduce: `scripts/gen_samples.py` regenerates the corpus;
`benchmarks/runner.py` runs the manifest-driven harness.

---

## Project layout

```text
python/opendoc_ai/
+-- schemas/         # canonical document contract (Pydantic v2, v1.0)
+-- pipeline.py      # load -> route -> parse/OCR -> layout/tables/lang -> quality -> artifacts
+-- engines/         # native_pdf, docling (opt.), render, ocr/{paddle,easyocr,tesseract,rapid}
+-- ingestion/       # upload validation (magic bytes, limits, bomb guard)
+-- routing/         # native vs OCR/hybrid page decision
+-- layout/          # heuristic block classifier (wired, guarded)
+-- tables/          # page.find_tables() wrapper (wired, guarded)
+-- extraction/      # rule-based KIE + evidence linking (KIE opt-in)
+-- preprocessing/   # grayscale/denoise/deskew/threshold (wired when cv2 present)
+-- quality/         # quality checks + extra rules (both wired)
+-- export/          # markdown, text, html, json, tables, chunks
+-- lang/            # vi/en detection (wired)
+-- security/        # process sandbox (wired into worker) + key validation
+-- observability/   # structured JSON logging, errors, metrics, tracing helpers
+-- eval/            # CER/WER/field/table metrics + benchmark runner
+-- db/              # SQLAlchemy models, repository, migrations, session
+-- storage/         # LocalObjectStore, S3ObjectStore, quarantine promotion
+-- workers/         # sandboxed worker loop + metrics
+-- api/             # FastAPI app, SSE, auth, ratelimit, audit, metrics, authz
+-- cli.py           # opendoc parse|batch|validate|info

apps/web/            # Next.js 14 + React 18 + Tailwind UI
packages/contracts/  # OpenAPI 3.1 + canonical JSON Schema
packages/api-client/ # framework-agnostic TypeScript client
datasets/            # manifest schema + 10 synthetic Vietnamese PDFs
benchmarks/          # runner, configs, dated reports
infra/docker/        # Dockerfile.api, Dockerfile.worker, Dockerfile.web
docs/                # ADRs, guides, operations runbooks, learning/error logs
tests/               # pytest suite + deterministic fixtures
docker-compose.yml   # api + worker + web (+ optional postgres/s3)
```

---

## Known gaps vs Master Plan

Honest snapshot after the 2026-12-05 integration pass (feature flags off by default unless noted). "Partial" means code exists
and is tested but does not fully meet the plan's wording.

| Plan section | Capability | Status | Notes |
|---|---|---|---|
| §13.2 | Presigned POST → `complete-upload` two-step client protocol | **Partial** | Two-step flow works end-to-end. `OPENDOC_PRESIGN_ENABLED=true` attaches `presign_upload()` output (S3 = real signed PUT; local = API-relative URL still via API). Sessions are DB-backed (`upload_sessions` table, 15-min TTL) so any API replica can serve PUT/complete. |
| §13.4 | Idempotency key | **Partial** | `Idempotency-Key` on upload/reprocess backed by durable `IdempotencyStore` (object store, TTL `OPENDOC_IDEMPOTENCY_TTL_SECONDS`) plus an in-process cache. Reservation is atomic only within one process (GIL `setdefault`); concurrent same-key requests across API replicas are not coordinated. |
| §12.1 | `artifact_type` DB enum | **Partial** | `CheckConstraint` over the 9 plan values; stored as `String(64)`. |
| §12.2 | `rebuild-index` command | **Not applicable** | Derived index tables are deliberately omitted (ADR); the canonical artifact is the source of truth. |
| §7.2/§10 | Hybrid routing merge | **Works** | Native spans kept; OCR added only in uncovered regions, IoU + NFC-text dedup. |
| §14 | Model registry, version pinning, calibration | **Partial** | `eval/registry.py` + `eval/calibration.py` land and are tested; not wired into the pipeline or an API export endpoint yet. |
| §14.4 | LLM extraction strategy | **Missing** | KIE is regex-based; `OPENDOC_LLM_*` is unused. |
| §15.3–15.6 | Benchmark breadth, fair-comparison metadata | **Works** | Clean + scan OCR benchmarks dated under `benchmarks/reports/`; `collect_metadata()` captures hardware/cold-start; `eval/error_report.py` §15.5 taxonomy. |
| §15.4 | Golden dataset with boxes/reading order/tables | **Partial** | 10 synthetic samples with ground-truth text/fields; no bbox/order/table annotations. |
| §16.2 | Public dataset integration (FUNSD/SROIE/…) | **Partial** | CORD + SROIE 20-row reference subsets downloaded (licenses in `THIRD_PARTY_DATASETS.md`); FUNSD/DocVQA/etc. not present. |
| §17.3 | seccomp / no-network / read-only rootfs for parsers | **Partial** | RLIMIT memory/CPU/wall-clock + hard kill + poison detection implemented; seccomp/network isolation is a deployment concern not enforced by code. |
| §17.2 | Rate limit / quota | **Partial** | Middleware + helpers wired (`OPENDOC_RATE_LIMIT_*`, `OPENDOC_QUOTA_BYTES_PER_WORKSPACE`), but limit state is in-process per replica — a shared store (e.g. Redis) for a distributed/global limit is not implemented. |
| FR-009 / §17.5 | Document/artifact deletion per retention policy | **Partial** | Soft-delete hides content: document detail/list/reprocess → 404; run content endpoints → 410 `document_deleted`; RAG search excludes soft-deleted docs. Physical object GC + retention job still missing — original PDFs and run artifacts are retained until a follow-up job lands (plan requires confirming objects vanish from storage, not just the row). FR-009 is not done. |
| §17.6 | TLS, encryption at rest, secret manager | **Partial** | TLS helpers (`api/tls.py`, `scripts/gen_dev_certs.py`) and AES-GCM `security/encrypt.py` + `security/secrets.py` exist and are tested; when `OPENDOC_ENCRYPTION_KEY` is set, `storage/factory.get_store()` wraps the store in `EncryptedObjectStore` so put/get are encrypted (API and worker both use `get_store()`); TLS not enabled unless `OPENDOC_TLS_*` set. |
| §19.2 | Prometheus-style `/metrics` endpoint | **Works** | `/metrics` mounted (Prometheus text format) + `MetricsMiddleware` records per-method request counts/latency; worker job counters and queue depth gauges exposed. |
| §19.3 | Distributed tracing wired | **Partial** | `start_span`/`span_context` wired with a no-op fallback; spans are emitted only when OpenTelemetry is installed and a tracer is configured. |
| §20 | RabbitMQ queue | **Partial** | `queue/rabbitmq.py` + worker prefer-consume/fallback wired when `OPENDOC_RABBITMQ_URL` set (ADR-006). Default remains DB queue; API does not yet publish job envelopes to MQ. |
| §21 | NestJS control plane | **Replaced** | Python-first per §26.2; FastAPI control plane documented in ADRs. |
| §25 | Release tags, CHANGELOG | **Missing** | Version `0.1.0` in `pyproject.toml`; no tags yet. |
| — | Real scanned-document accuracy | **Partial** | Synthetic degraded scans measured (`benchmarks/reports/ocr-vi-scan-*.md`); physical scanner captures and multi-column layouts still untested. |
| — | Full BFF auth (user sessions on the Next.js proxy) | **Missing** | `/api/proxy/[...path]` injects the server-side `OPENDOC_API_KEY` so the browser never holds the secret, but there is no end-user login/session layer on the BFF itself. |
| — | Distributed rate limiting | **Missing** | See §17.2 — limiter buckets live in process memory; multi-replica effective limits multiply by replica count. |
| — | Idempotency concurrency across replicas | **Partial** | See §13.4 — in-process reservation is single-process only; durable `IdempotencyStore` has no cross-process compare-and-swap. |
| — | Physical object deletion after soft-delete | **Missing** | See FR-009 — soft-delete only hides content (410 on run content endpoints, RAG filtered); storage objects retained until a retention/GC job is implemented. |

---

## Roadmap

| Slice | Goal |
|---|---|
| Real-scan benchmark | Build a scanned (noisy, skewed) Vietnamese corpus; measure CER/WER per degradation type; tune preprocessing thresholds. |
| Presigned upload | Two-step upload session + `complete-upload`, S3 presigned POST. |
| Metrics endpoint | Prometheus `/metrics` for API, queue depth, worker, quality. |
| Queue scale-out | RabbitMQ or Redis Streams behind the same claim/ack contract. |
| Review loop | Persist human corrections back into a corrected canonical artifact + export. |
| Calibration | Confidence calibration on held-out labeled data before using thresholds for auto-accept. |

See [`OpenDoc_AI_Master_Plan.md`](OpenDoc_AI_Master_Plan.md) for the full blueprint.

---

## License

Apache-2.0 — see [`LICENSE`](LICENSE).

**PyMuPDF is AGPL-3.0.** It is the primary PDF engine and a hard runtime
dependency. Distributing OpenDoc AI as a network service or binary without
complying with AGPL-3.0 (or holding a commercial PyMuPDF license) is a
compliance risk. Details and the full dependency-license table are in
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md). Model weights (PaddleOCR,
EasyOCR) are licensed separately from their code and must be checked before
redistribution.
