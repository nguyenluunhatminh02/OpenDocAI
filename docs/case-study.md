# OpenDoc AI — Technical Case Study

**Document processing pipeline for Vietnamese invoices, receipts, and reports**

---

## The Problem

Vietnamese documents are hard to process automatically. Diacritics stack (ồ, ử, ự), fonts are inconsistent, and scanned receipts arrive rotated, skewed, or half-lit. Off-the-shelf OCR tools treat Vietnamese as an afterthought, and most document pipelines assume clean PDFs with embedded text layers.

OpenDoc AI is a self-hosted pipeline that ingests PDFs, decides per-page whether to extract native text or run OCR, normalizes everything into a canonical JSON schema, and produces markdown, structured fields, and review-ready artifacts. It runs on a laptop with zero configuration and scales to S3 + Postgres when needed.

---

## Architecture Decisions

### 1. Canonical coordinate frame (ADR-001)

Every bounding box in the system uses one frame: CropBox-relative points, origin top-left, y-down. Page width and height are the *rotated* CropBox dimensions. Adapters invert all transforms (render scale, rotation, deskew, CropBox offset) before writing a bbox. Raw engine coordinates, if kept for debugging, go into `attributes.raw_bbox`.

**Why it matters:** Overlay, review, and RAG citation features get boxes that line up on rotated and skewed pages. Without this, a `/Rotate 90` page would place overlays near the top-left instead of the right edge.

### 2. DB-backed job queue (ADR-002)

The MVP queue is the `processing_runs` table itself, polled by the worker loop every 0.5 seconds. No external broker. At-least-once semantics: a crash mid-run leaves the row in `processing`; `requeue_stale()` promotes it back to `queued` on the next worker boot. After three attempts, the run moves to `failed` with `error_code = RESOURCE_LIMIT_EXCEEDED`.

**Why it matters:** Zero extra infrastructure. SQLite is already the default. No broker to operate, monitor, or back up separately. Polling adds ~0.5s latency; acceptable for document jobs that run for seconds to minutes.

### 3. Local-first object storage (ADR-003)

Default storage is local disk under `$OPENDOC_DATA_DIR/objects/`. Keys are opaque and server-generated (UUIDs, run-scoped paths like `runs/{run_id}/{artifact_type}`). The `ObjectStore` protocol is the only storage surface the rest of the code touches. S3 is opt-in: set four `OPENDOC_S3_*` env vars and the factory picks `S3ObjectStore`.

**Why it matters:** New contributors can `make dev` and have a working system with no AWS account, no MinIO, no network. The canonical document artifact on object storage is the source of truth; the DB only holds pointers.

### 4. Optional engines behind guarded imports (ADR-005)

Every heavy dependency (PaddleOCR, EasyOCR, Docling, OpenCV, boto3) is imported inside a `try / except ImportError` block. Each engine exposes availability as `available() -> bool` instead of leaking a `ModuleNotFoundError`. The test suite passes with only core dependencies installed; tests that need an optional dependency are skipped at collection time.

**Why it matters:** A fresh `pip install -e .` gives a working pipeline with the native PDF engine and no 500MB download. Contributors can work on the schema, API, worker, or export modules without installing GPU stacks. Error messages for missing engines are explicit (`"PaddleOCR is not available in this environment."`) instead of a stack trace from deep inside a third-party import.

### 5. Quarantine upload pattern

Uploads go through a two-stage handshake: client POSTs to `/api/v1/documents`, the API validates magic bytes, size, page count, and password, then writes to `validated/{workspace}/{doc_id}/{version_id}/source{ext}`. The worker picks up the validated path, not the raw upload. This separates "user dropped a file" from "system accepted it as processable."

---

## Measured Results

All numbers pulled from benchmark reports checked into `benchmarks/reports/`. No fabricated metrics.

### Native PDF extraction (smoke benchmark, 2026-12-04)

- **Engine:** native-pdf v0.1.0
- **Dataset:** 10 synthetic Vietnamese documents (5 invoices, 4 reports, 1 receipt)
- **Success rate:** 10/10 (100%)
- **Mean duration per sample:** 8.52 ms
- **Latency p50/p95:** 6.47 ms / 16.72 ms
- **Total elements extracted:** 93 (mean 9.3 per sample)
- **Hardware:** 11th Gen Intel i7-11850H, 62.5 GB RAM, CPU-only

Native extraction is fast because it reads the PDF text layer directly — no OCR, no rendering. This is the happy path for born-digital PDFs.

### OCR on Vietnamese documents (clean baseline, 2026-12-04)

- **Dataset:** 10 synthetic Vietnamese documents rendered at 200 DPI
- **Metric:** Character Error Rate (CER) and Word Error Rate (WER) against ground truth

| Engine | Samples | Mean CER | Mean WER | Mean Time |
|---|---|---|---|---|
| PaddleOCR 3.8 (PP-OCRv6 vi) | 10 | **7.79%** | 33.37% | 38.6s |
| EasyOCR 1.7 (vi+en) | 10 | 14.66% | **20.34%** | 17.3s |

**Analysis:** PaddleOCR has nearly half the character error rate (7.8% vs 14.7%), meaning it recognizes Vietnamese diacritics more accurately. However, its word error rate is higher (33% vs 20%) because it tends to split words into smaller fragments. EasyOCR is ~2x faster and preserves word boundaries better, but makes more character-level mistakes (e.g., "tiển" instead of "tiền").

**Recommendation:** Use PaddleOCR as the default for Vietnamese documents when quality matters; EasyOCR when speed matters or as a fallback.

### OCR on degraded scans (2026-12-05)

- **Dataset:** 10 synthetic scan-like PNGs with degradations (noise, blur, skew, jpeg, low_contrast, uneven_light)
- **Engine:** PaddleOCR 3.x
- **Mean CER:** 8.26% (vs 7.79% clean baseline → delta **+0.47 pp**)
- **Mean WER:** 36.49% (vs 33.37% clean baseline → delta **+3.12 pp**)
- **Mean time per sample:** 42.6 seconds

**Per-degradation breakdown:**

| Degrade type | N | Mean CER | Mean WER |
|---|---|---|---|
| noise | 2 | 6.98% | 31.53% |
| blur | 2 | 8.66% | 35.06% |
| skew | 2 | 8.17% | 34.84% |
| jpeg | 2 | 8.09% | 37.68% |
| low_contrast | 1 | 8.49% | 44.16% |
| uneven_light | 1 | 10.29% | 42.50% |

Scan degradations raise error rates relative to the clean 200-DPI renders; the size of the gap is the honest cost of scan noise/skew/compression for this engine. Uneven lighting and low contrast are the worst offenders.

### Field-level key information extraction (2026-12-06)

- **Mode:** offline baseline, no network/LLM
- **Datasets:** CORD (20 receipts) + SROIE (20 receipts) reference subsets
- **Metric:** micro precision/recall/F1 over field occurrences; exact string match after normalization

| Dataset | N | Precision | Recall | F1 | Exact Match |
|---|---|---|---|---|---|
| CORD | 20 | 0.620 | 0.690 | 0.653 | 25.0% |
| SROIE | 20 | 0.753 | 0.725 | 0.739 | 25.0% |
| **Overall** | 40 | **0.686** | **0.709** | **0.697** | **25.0%** |

**Per-field F1 (overall micro):**

| Field | Precision | Recall | F1 |
|---|---|---|---|
| date | 0.950 | 0.950 | **0.950** |
| cash | 1.000 | 0.733 | 0.846 |
| subtotal | 0.917 | 0.786 | 0.846 |
| change | 1.000 | 0.667 | 0.800 |
| total | 0.686 | 0.615 | 0.649 |
| company | 0.475 | 0.950 | 0.633 |
| tax | 1.000 | 0.375 | 0.545 |
| address | 0.444 | 0.600 | 0.511 |
| discount | 0.000 | 0.000 | 0.000 |

**Observations:** Date extraction is strong (F1 0.95). Numeric fields (cash, subtotal, change) do well when present. Company and address suffer from false positives — the regex baseline over-matches. Discount extraction is broken (0.0 F1) because the rule set does not cover the CORD discount format. This is an offline regex baseline; an LLM-backed extractor would improve recall on ambiguous fields.

---

## Trade-offs

### SQLite as the default database

SQLite is single-writer, which caps the system at one active worker process. For MVP and local development this is fine — zero config, works on a laptop, works in CI. But a real multi-node deployment must swap to Postgres first. The `claim_next_run` query uses optimistic locking (read-then-update inside a transaction), which is sufficient for a single worker but would need `SELECT ... FOR UPDATE SKIP LOCKED` for concurrent consumers.

**Honest assessment:** SQLite is the right default for getting started, but it is a known ceiling. The upgrade path is mechanical (change `OPENDOC_DATABASE_URL`, ensure the worker and API can reach the DB), but it is not zero-cost.

### AGPL-licensed PyMuPDF

PyMuPDF (the PDF engine) is AGPL-licensed. This is fine for internal use and open-source projects, but it is a licensing risk for commercial deployments that do not want to open-source their own code. The engine adapter pattern means swapping in a different PDF library (e.g., pdfium, qpdf) is contained, but no alternative is wired up today.

**Honest assessment:** PyMuPDF is fast and feature-rich, but the AGPL license is a landmine for some customers. Documented in the architecture overview; no mitigation beyond "be aware."

### In-process rate limiting

The API has no external rate limiter (no Redis, no API gateway). Rate limiting, when present, is in-process and per-worker. This is fine for single-node deployments but does not protect against distributed denial-of-service or coordinate rate limits across multiple API instances.

**Honest assessment:** Good enough for MVP. A real deployment needs an API gateway or a Redis-backed rate limiter. The `ApiKeyMiddleware` enforces API keys when `OPENDOC_API_KEY` is set, but it does not throttle.

### No golden-file regression tests on canonical JSON

The test suite exercises schema contracts, upload validation, routing, quality rules, exports, KIE, evidence, metrics, sandbox, storage, SSE, and API e2e — but there are no golden-file regression tests on the canonical JSON output. If the extraction logic changes, the test suite will not catch subtle drift in the document structure unless a schema contract breaks.

**Honest assessment:** A gap. Golden files would catch regressions in text extraction, bbox placement, and element ordering. Not hard to add, but not done yet.

---

## What Was Learned

### The rotation matrix bug (a story about coordinate frames)

Early in development, a test failed: on a `/Rotate 90` page, a naive overlay would be placed near the top-left instead of the right edge. The cause: PyMuPDF `get_text()` returns bboxes in the *unrotated* page frame, but `page.rect` is the *rotated* CropBox. Writing the raw bbox into a normalized frame mixed two coordinate systems.

The fix: `_bbox_from_rect` applies `page.rotation_matrix` and divides by `page.rect` (rotated) dimensions. A regression test (`test_rotation_is_inverted_into_rotated_frame`) ensures this never breaks silently.

**Lesson:** Coordinate systems are load-bearing. If you do not invert transforms explicitly, overlays drift, citations misalign, and review UIs place highlights in the wrong place. The canonical frame decision (ADR-001) exists because of this bug.

### The font selection problem (a story about OCR validity)

The OCR benchmark used synthetic Vietnamese documents generated by `scripts/gen_samples.py`. The initial font did not support Vietnamese diacritics, which meant the rendered PNGs had missing glyphs (boxes or blank spaces) where diacritics should be. OCR on those images would produce garbage, and the CER/WER numbers would be meaningless — not because the OCR engine was bad, but because the input was broken.

The fix: switch to DejaVu Sans, which has full Vietnamese diacritic coverage. The benchmark report now states explicitly: "generated by `scripts/gen_samples.py` with DejaVu Sans font (supports Vietnamese diacritics)."

**Lesson:** Benchmark validity depends on input validity. If your synthetic data has rendering bugs, your OCR metrics are lies. Always inspect the rendered input before trusting the output. This is why the benchmark report documents the font choice — so someone else can reproduce the result and know the input was sound.

### The `pytest.raises` trap

A test failed with `Failed: DID NOT RAISE ValidationError`. The cause: the `with pytest.raises(...)` block contained a harmless `BBox(...).model_validate(...)` sanity call before the real failing call. The block exits only on the *first* exception; the placeholder call never raised, so the real call was never reached the way intended.

The fix: put only the failing statement inside `pytest.raises`. Removed the sanity call.

**Lesson:** `pytest.raises` is not a "catch any exception in this block" tool. It exits on the first exception. If you put multiple calls inside, only the first one matters. This is documented behavior, but it is easy to forget when you are writing setup code inside the block.

### Engine availability as a first-class concept

The optional-engines decision (ADR-005) started as a packaging concern ("how do we keep the install small?") but became an architectural principle: every external dependency exposes availability as a boolean probe (`available() -> bool`), and the registry never crashes when a dependency is missing. This made the test suite green on minimal environments and made error messages explicit (`"PaddleOCR is not available in this environment."`) instead of a stack trace from deep inside a third-party import.

**Lesson:** Feature flags and availability probes are not the same thing. A feature flag says "this is turned off." An availability probe says "this cannot run here." The distinction matters for error messages and for CI.

---

## What Is Not Done

- No LLM-backed field extractor (the KIE baseline is regex-only; F1 0.697 is the ceiling for rules).
- No golden-file regression tests on canonical JSON.
- No `requeue_stale` / dead-letter integration test.
- No crash/OOM parser regression test.
- No OCR engine actually exercised end-to-end on a real (non-synthetic) document.
- Preprocessing (deskew, denoise, threshold) is wired but never imported by the pipeline.
- Layout classification and table extraction are called conditionally and often no-ops.
- The rich language detector is dead code; the pipeline uses a one-liner diacritic heuristic.

These are documented gaps, not hidden ones. The architecture overview lists them explicitly.

---

## Reproduction

```bash
cd /home/kronosss2002/Desktop/AI_APPLIED/OpenDocAI
. .venv/bin/activate
export PYTHONPATH=$PWD/python

# Run the test suite
python -m pytest -o addopts="" -q --tb=short

# Run benchmarks
python benchmarks/run_scan_benchmark.py --date 2026-12-05
python benchmarks/run_field_benchmark.py --date 2026-12-06
```

All benchmark reports are in `benchmarks/reports/`. All architecture decisions are in `docs/decisions/`. The learning log is in `docs/learning-log.md`. The error log is in `docs/errors.md`.

---

## Summary

OpenDoc AI is a document processing pipeline that makes honest trade-offs: SQLite over Postgres for simplicity, local storage over S3 for zero-config, guarded imports over heavy defaults for fast CI, and a canonical coordinate frame over raw engine output for overlay correctness. The benchmark numbers are real, the gaps are documented, and the bugs that shaped the architecture (rotation matrix, font selection, pytest.raises) are recorded in the learning log and error log so they do not happen twice.

The system processes Vietnamese invoices, receipts, and reports with 7.79% CER on clean documents (PaddleOCR), 8.26% CER on degraded scans, and 0.697 F1 on field-level key information extraction (offline regex baseline). It runs on a laptop with zero configuration and scales to S3 + Postgres when needed. The code is tested (1286 passed, 7 skipped), the architecture is documented (6 ADRs), and the decisions are justified by the constraints of the problem.
