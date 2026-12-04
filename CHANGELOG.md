# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-04

### Added

- **Core pipeline:** upload validation (PDF/PNG/JPEG magic bytes, size/page
  limits, sha256), per-page routing (native vs OCR/hybrid heuristic), native
  PDF text extraction via PyMuPDF, canonical JSON v1.0 output with provenance
  and bounding boxes.
- **Async job processing:** FastAPI → DB queue → background worker → object
  store artifacts. At-least-once semantics via `requeue_stale`.
- **API endpoints:** document upload, run status polling, artifact retrieval,
  Markdown/JSON export, review annotations.
- **Storage:** `LocalObjectStore` (default) and import-guarded `S3ObjectStore`
  (boto3 optional).
- **Database:** SQLAlchemy models (workspaces, documents, versions, runs,
  artifacts, review) with SQLite default and optional PostgreSQL support.
  Migration module (`ensure_schema`).
- **CLI:** `opendoc parse`, `batch`, `validate`, `info` commands.
- **OCR adapters (optional):** Tesseract (`pytesseract`) and PaddleOCR
  adapters behind import guards; OCR registry with availability detection.
- **Document engine adapter (optional):** Docling engine behind import guard.
- **Layout classification:** rule-based layout module (library, unit-tested).
- **Table extraction:** table detection and extraction module (library,
  unit-tested).
- **KIE extraction:** regex-based key-information extraction (library,
  unit-tested).
- **Preprocessing:** image grayscale, deskew, denoise, threshold via OpenCV
  (optional, import-guarded).
- **Quality checks:** `EMPTY_PAGE` / `EMPTY_DOCUMENT` detection, succeeded /
  review_required / failed verdicts.
- **Text normalisation:** Unicode NFC, whitespace collapsing, diacritic
  handling.
- **Language detection:** diacritic-based Vietnamese/English heuristic.
- **Security sandbox:** `run_with_limits` (wall-clock timeout, memory caps)
  module (library, unit-tested).
- **Observability:** structured logging module and worker metrics module
  (library, unit-tested).
- **SSE live status:** Server-Sent Events router for run progress (library,
  unit-tested, not yet mounted).
- **API-key auth:** `require_api_key` dependency and `ApiKeyMiddleware`
  (library, unit-tested, not yet mounted).
- **Benchmark runner:** evaluation harness with metric computation
  ( invocable manually).
- **Next.js UI scaffold:** upload form, document list, run detail with status
  polling, bbox overlay, table review, export link (App Router, React 18,
  Tailwind CSS).
- **Docker Compose topology:** api, worker, web services; optional `postgres`
  and `s3` (SeaweedFS) profiles.
- **CI/CD:** GitHub Actions workflow (pytest on Python 3.12, typecheck on
  Node 20), dependency-audit workflow, secret-scan workflow.
- **Governance:** CONTRIBUTING.md, CODE_OF_CONDUCT.md, SECURITY.md,
  THIRD_PARTY_NOTICES.md, issue/PR templates, ADRs (001–005).
- **Golden dataset seed:** 10 synthetic Vietnamese PDFs with ground-truth text
  and fields in `datasets/samples/`.
- **Test suite:** 290 tests covering schema validation, pipeline wiring,
  routing, export, auth, SSE, quality rules, migrations, Dockerfiles,
  Makefile targets, and more.

### Known limitations at 0.1.0

- No OCR engine installed by default; scanned pages produce empty output
  without `pytesseract`, `paddleocr`, or `docling`.
- Layout, tables, KIE, preprocessing, sandbox, structured logging, worker
  metrics, SSE, and API-key auth are library modules not yet wired into the
  production pipeline/worker/app.
- PNG/JPEG uploads pass validation but the pipeline opens every file as PDF.
- `format=txt` export uses Markdown renderer; dedicated text renderer exists
  but is not wired to the HTTP endpoint.
- `ensure_schema` migration runner is not invoked at production startup.
- Makefile `benchmark` target references wrong module path.
