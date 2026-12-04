# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-04

First public release: working vertical slice of the Document Intelligence
Engine — upload → routing → extraction → canonical JSON → export, with an
async job path, CLI, Next.js review UI scaffold, and Docker Compose topology.

### Added

- **Core pipeline:** upload validation (PDF/PNG/JPEG magic bytes, size/page
  limits, sha256, password-protected PDF rejection), per-page routing
  (native vs OCR/hybrid heuristic incl. invisible pre-baked OCR-layer
  detection), native PDF text extraction via PyMuPDF, canonical JSON v1.0
  output with provenance, warnings, and bounding boxes.
- **PNG/JPEG end-to-end ingestion:** image uploads are wrapped into a
  single-page PDF for the OCR path; deskew/denoise preprocessing is applied
  when the optional OpenCV backend is installed (with first-order bbox
  inverse of the deskew rotation).
- **Async job processing:** FastAPI → DB queue → background worker → object
  store artifacts. At-least-once semantics via `requeue_stale`.
- **API endpoints:** document upload, run status polling, artifact
  retrieval, Markdown/JSON export, review annotations, completion handling.
- **OCR adapters (optional, import-guarded):** PaddleOCR, EasyOCR
  (Vietnamese diacritic support), RapidOCR (CPU/ONNX fallback), and
  Tesseract — with registry-based selection preferring Vietnamese-capable
  engines. No engine is installed by default.
- **Document engine adapter (optional):** Docling behind an import guard.
- **Storage:** `LocalObjectStore` (default) and import-guarded
  `S3ObjectStore` (boto3 optional).
- **Database:** SQLAlchemy models (workspaces, documents, versions, runs,
  artifacts, review) with SQLite default and optional PostgreSQL support;
  migration module (`ensure_schema`).
- **CLI:** `opendoc parse`, `batch`, `validate`, `info`.
- **Layout classification:** rule-based module (library, unit-tested).
- **Table extraction:** detection and extraction module (library,
  unit-tested).
- **KIE extraction:** regex-based key-information extraction (library,
  unit-tested).
- **Quality checks:** `EMPTY_PAGE` / `EMPTY_DOCUMENT` detection; succeeded /
  review_required / failed verdicts.
- **Error taxonomy:** 14 canonical error codes (`observability/errors.py`,
  Master Plan §19.4) with safe public messages and exception classification.
- **Text normalisation:** Unicode NFC, whitespace collapsing, diacritic
  handling.
- **Language detection:** diacritic-based Vietnamese/English heuristic.
- **Security sandbox:** `run_with_limits` (wall-clock timeout, memory caps)
  (library, unit-tested).
- **Observability:** structured logging and worker metrics modules
  (library, unit-tested).
- **SSE live status:** Server-Sent Events router for run progress (library,
  unit-tested, not yet mounted).
- **API-key auth:** `require_api_key` dependency and `ApiKeyMiddleware`
  (library, unit-tested, not yet mounted).
- **Benchmark runner:** evaluation harness with metric computation; first
  smoke report (`benchmarks/reports/smoke-2026-12-04.md`).
- **Next.js UI scaffold:** upload form, document list, run detail with
  status polling, bbox overlay, table review, export link (App Router,
  React 18, Tailwind CSS).
- **Docker Compose topology:** api, worker, web services; optional
  `postgres` and `s3` (SeaweedFS) profiles.
- **CI/CD:** GitHub Actions (pytest on Python 3.12, typecheck on Node 20),
  dependency-audit, secret-scan, and SBOM workflows; Dependabot config.
- **Governance:** CONTRIBUTING.md, CODE_OF_CONDUCT.md, SECURITY.md,
  THIRD_PARTY_NOTICES.md, CHANGELOG.md, issue/PR templates, labels
  (`.github/labels.yml`), ADRs 001–005.
- **Golden dataset seed:** 10 synthetic Vietnamese PDFs with ground-truth
  text and fields in `datasets/samples/`.
- **Test suite:** 422 collected tests covering schema validation, pipeline
  wiring, routing, export, auth, SSE, quality rules, error taxonomy,
  migrations, Dockerfiles, Makefile targets, Postgres optionality, and more.

### Known limitations at 0.1.0

- No OCR engine is installed by default; scanned pages produce empty output
  without one of the optional extras (`ocr`, `ocr-easy`, `ocr-rapid`,
  `ocr-paddle`).
- Layout, tables, KIE, structured logging, worker metrics, SSE, and
  API-key auth are library modules not yet wired into the production
  pipeline/worker/app.
- `format=txt` export reuses the Markdown renderer; a dedicated plain-text
  renderer exists but is not wired to the HTTP endpoint.
- `ensure_schema` migration runner is not invoked at production startup
  (`init_db` only runs `create_all`).
- Makefile `benchmark` target references the wrong module path.
- Production hardening gaps (auth defaults, rate limits, TLS, sandboxed
  parsing in the worker) are documented in the README "Known gaps" table.
