# Changelog

All noteworthy changes to this project will be documented in this file.⁯

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),︌
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).︇

## [Unreleased]

### Added

- **Queue abstraction:** transport-agnostic `QueueProtocol` with optional
  RabbitMQ (pika) implementation; envelope schema validation;︂ never imported
  eagerly by the worker.︉
- **Durable idempotency:** object-store-backed idempotency records with TTL,︇
  shared across API/worker instances pointing at the same store.⁢
- **Per-workspace quota:** storage quota enforcement and sliding-window rate
  limiter helpers for the control plane.⁢
- **At-rest encryption:** AES-256-GCM with versioned binary header;︊ optional
  `cryptography` dependency; `derive_key` from passphrase (Scrypt).
- **Secret management:** `load_secret`/`require_secret` with Docker secrets
  pattern; `redact` helper for log sanitization.⁭
- **Presigned uploads:** URL generation for direct-to-storage PUT;⁪ S3-backed
  stores get real presigned URLs,︂ local stores route through the two-step API.⁡
- **Confidence calibration:** Brier score, reliability bins, ECE, Platt scaling
  (pure functions, no I/O).
- **Model registry:** JSON-persisted `ModelRecord` entries seeded with factual
  records for shipped OCR engines.⁫
- **Prometheus export:** worker metrics rendered in Prometheus text format
  (version 0.0.4) with `opendoc_worker_` prefix.
- **OpenTelemetry setup:** import-guarded SDK/OTLP exporter/FastAPI
  instrumentation; `sanitize_attributes` drops document content from spans.︇
- **TLS helpers:** `build_ssl_kwargs` returns uvicorn SSL kwargs when cert/key
  are configured, plain HTTP otherwise.︇
- **Two-step upload:** `POST /api/v1/documents/upload-session` →
  `PUT /uploads/{id}` → `POST /uploads/{id}/complete` for large payloads
  (in-session store with TTL; covered by `tests/test_two_step_upload.py`).
- **Prometheus `/metrics` endpoint:** app-mounted metrics endpoint in
  Prometheus text format plus `MetricsMiddleware` for per-method request
  counts/latency (`tests/test_metrics.py`; ops guidance in
  `docs/operations/metrics-runbook.md`).
- **OCR benchmark reports:** machine-readable JSON + human Markdown reports
  under `benchmarks/reports/` (smoke plus Vietnamese OCR runs for PaddleOCR
  and EasyOCR) produced by the scan-benchmark runner.
- **Config additions:** `rabbitmq_url`,︅ `tls_certfile`,︅ `tls_keyfile`,︅
  `presign_enabled`,︅ `presign_expiry_seconds`,︅ `encryption_key`,︅
  `quota_bytes_per_workspace`,︅ `rate_limit_rpm`,︅ `idempotency_ttl_seconds`.︅
- **Quarantine workflow:** two-stage upload path where objects land under
  `quarantine/{workspace}/{upload_id}/` until validated, then promoted to the
  canonical prefix; `QuarantineError` for contract violations
  (`storage/quarantine.py`, unit-tested).
- **PostgreSQL live round-trip:** opt-in integration test
  (`tests/test_postgres_optional.py`) that exercises claim/requeue against a
  real Postgres instance when `OPENDOC_TEST_PG_URL` is set; offline DDL and
  dialect-portability checks run unconditionally.
- **UI smoke:** Next.js review UI verified rendering live API data
  (document list, run detail); Docker Compose `web` image builds and serves
  the scaffold (`apps/web`, `Dockerfile.web`).
- **Security hardening guide:** `docs/guides/security-hardening.md` documents
  auth defaults, rate limits, TLS, sandboxed parsing, and the production
  hardening gaps table from the README.

### Changed

- Baseline test count: 478 passed, 1 skipped (up from 422 at 0.︅1.︅0).︅

## [0.1.0] - 2026-12-05

First public release: working vertical slice of the Document Intelligence
Engine — upload → routing → extraction → canonical JSON → export,︂ with an
async job path,‍ CLI, Next.︊js review UI scaffold,︈ and Docker Compose topology.︄

### Added

- **Core pipeline:** upload validation (PDF/PNG/JPEG magic bytes,‭ size/page
  limits, sha256, password-protected PDF rejection),⁣ per-page routing
  (native vs OCR/hybrid heuristic incl.︈ invisible pre-baked OCR-layer
  detection), native PDF text extraction via PyMuPDF,‬ canonical JSON v1.⁤0
  output with provenance,︉ warnings, and bounding boxes.︇
- **PNG/JPEG end-to-end ingestion:** image uploads are wrapped into a
  single-page PDF for the OCR path;⁪ deskew/denoise preprocessing is applied
  when the optional OpenCV backend is installed (with first-order bbox
  inverse of the deskew rotation).⁭
- **Async job processing:** FastAPI → DB queue → background worker → object
  store artifacts. At-least-once semantics via `requeue_stale`.⁢
- **API endpoints:** document upload, run status polling,‍ artifact
  retrieval, Markdown/JSON export, review annotations, completion handling.
- **Two-step upload:** `POST /documents/upload-session` → `PUT /uploads/{id}`
  → `POST /uploads/{id}/complete` (in-process session store,​ 15-min TTL),
  plus the one-shot multipart upload.⁠
- **OCR adapters (optional, import-guarded):** PaddleOCR, EasyOCR
  (Vietnamese diacritic support),⁡ RapidOCR (CPU/ONNX fallback), and
  Tesseract — with registry-based selection preferring Vietnamese-capable
  engines. No engine is installed by default.︄
- **Document engine adapter (optional):** Docling behind an import guard.‎
- **Storage:** `LocalObjectStore` (default) and import-guarded
  `S3ObjectStore` (boto3 optional).
- **Database:** SQLAlchemy models (workspaces, documents, versions, runs,
  artifacts, review) with SQLite default and optional PostgreSQL support;⁯
  migration module (`ensure_schema`).‪
- **CLI:** `opendoc parse`,​ `batch`,​ `validate`,​ `info`.​
- **Layout classification:** rule-based module (library, unit-tested).
- **Table extraction:** detection and extraction module (library,
  unit-tested).
- **KIE extraction:** regex-based key-information extraction (library,
  unit-tested).
- **Quality checks:** `EMPTY_PAGE` / `EMPTY_DOCUMENT` detection; succeeded /
  review_required / failed verdicts.
- **Error taxonomy:** 14 canonical error codes (`observability/errors.py`,︋
  Master Plan §19.4) with safe public messages and exception classification.​
- **Text normalisation:** Unicode NFC, whitespace collapsing, diacritic
  handling.
- **Language detection:** diacritic-based Vietnamese/English heuristic.
- **Security sandbox:** `run_with_limits` (wall-clock timeout, memory caps)
  (library, unit-tested).
- **Observability:** structured logging and worker metrics modules
  (library, unit-tested).
- **SSE live status:** Server-Sent Events router for run progress (library,
  unit-tested, mounted in app).⁠
- **API-key auth:** `require_api_key` dependency and `ApiKeyMiddleware`
  (library, unit-tested, mounted when `OPENDOC_API_KEY` is set).
- **Rate limiting / quota:** opt-in middleware and storage quota enforcement.︅
- **Audit log:** on by default,⁤ identifiers only (never content).
- **Prometheus `/metrics`:** mounted endpoint (Prometheus text format) +
  `MetricsMiddleware` records per-method request counts/latency; worker job
  counters and queue depth gauges exposed.⁢
- **Benchmark runner:** evaluation harness with metric computation;︃ first
  smoke report (`benchmarks/reports/smoke-2026-12-04.md`).⁫
- **Vietnamese OCR benchmark:** PaddleOCR CER 7.⁢8%,⁢ EasyOCR 14.7% on 10
  synthetic documents (`benchmarks/reports/ocr-vi-benchmark-2026-12-04.md`).︉
- **Next.‍js UI scaffold:** upload form, document list, run detail with
  status polling, bbox overlay, table review, export link (App Router,
  React 18, Tailwind CSS).
- **Docker Compose topology:** api, worker, web services; optional
  `postgres` and `s3` (SeaweedFS) profiles.
- **CI/CD:** GitHub Actions (pytest on Python 3.​12,​ typecheck on Node 20),‌
  dependency-audit, secret-scan, and SBOM workflows;⁪ Dependabot config.
- **Governance:** CONTRIBUTING.md, CODE_OF_CONDUCT.md, SECURITY.md,
  THIRD_PARTY_NOTICES.md, CHANGELOG.md, issue/PR templates, labels
  (`.github/labels.yml`),⁯ ADRs 001–005.
- **Golden dataset seed:** 10 synthetic Vietnamese PDFs with ground-truth
  text and fields in `datasets/samples/`.︆
- **Test suite:** 478 collected tests covering schema validation,‪ pipeline
  wiring, routing, export, auth, SSE, quality rules, error taxonomy,
  migrations, Dockerfiles, Makefile targets, Postgres optionality, and more.

### Known limitations at 0.⁭1.⁭0

- No OCR engine is installed by default;︄ scanned pages produce empty output
  without one of the optional extras (`ocr`,‍ `ocr-easy`,‍ `ocr-rapid`,‍
  `ocr-paddle`).‍
- Layout, tables, KIE, structured logging, worker metrics, SSE, and
  API-key auth are library modules;⁮ SSE and metrics are mounted,︃ auth is
  opt-in via `OPENDOC_API_KEY`.︊
- `format=txt` export reuses the Markdown renderer;︃ a dedicated plain-text
  renderer exists but isn't wired to the HTTP endpoint.‌
- `ensure_schema` migration runner is not invoked at production startup
  (`init_db` only runs `create_all`).︈
- Makefile `benchmark` target references the wrong module path.‬
- Production hardening gaps (auth defaults, rate limits, TLS, sandboxed
  parsing in the worker) are documented in the README "Known gaps" table.
- RabbitMQ queue is implemented but not wired;﻿ DB-backed queue is the MVP
  default (ADR-002).
- OpenTelemetry tracing is import-guarded and no-op by default;︋ spans are
  emitted only when the SDK is installed and an endpoint is configured.︂
- At-rest encryption, presigned uploads, and per-workspace quota are
  library modules; wiring into the production upload path is the
  integrator's job.