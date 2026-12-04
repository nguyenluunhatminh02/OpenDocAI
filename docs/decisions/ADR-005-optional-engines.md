# ADR-005 — Optional engines behind guarded imports

- **Status:** Accepted
- **Date:** 2026-12-04
- **Context:** The pipeline supports multiple extraction engines
  (`engines/docling_engine.py`, `engines/ocr/paddle.py`, `engines/ocr/tesseract.py`)
  and optional preprocessing (`preprocessing/image.py` uses `cv2`). These
  dependencies are heavy (hundreds of MB, system libraries, GPU wheels) and
  most deployments will use only one. We need the package to import and the
  test suite to run on a machine that has none of them installed.

## Decision

1. Every heavy dependency is imported inside a **`try / except ImportError`**
   (or `except Exception`) block at the top of the module that uses it, so the
   module remains importable regardless. `storage/s3.py` guards `boto3` this
   way; `preprocessing/image.py` guards `cv2`; `docling_engine.py` and the OCR
   engines probe their deps in an `available()` method / property.
2. Each engine/backend exposes availability as **`available() -> bool`**
   (docling) or a bool attribute `self.available` (PaddleOCR, Tesseract,
   `S3ObjectStore.available`) instead of leaking a `ModuleNotFoundError`.
   `engines/ocr/registry.py::available_ocr_engine()` returns the first
   available engine and never crashes when none is present; asking for an
   unavailable engine by name raises a clear `RuntimeError`
   (e.g. `"PaddleOCR is not available in this environment."`).
3. The **test suite must pass with only the core dependencies installed**.
   Tests that need an optional dependency are skipped at collection time via
   `pytest.importorskip(...)` (e.g. `tests/test_preprocessing.py` does
   `pytest.importorskip("cv2")`), or with a `pytest.mark.skipif` on the
   available tool, so CI stays green on the minimal environment.
4. `pyproject.toml` lists only the real core deps (`pydantic`, `pymupdf`);
   its only extra today is `[dev] = ["pytest"]`. Per-engine extras
   (`[docling]`, `[ocr]`, `[gpu]`) are **not yet declared** and are added only
   once the packaging story matures — until then optional engines are
   installed manually and detected via their `available` probe.

## Consequences

- A fresh `pip install -e .` gives a working pipeline with the native PDF
   engine and Tesseract-style OCR stubs; no 500MB download.
- Contributors can work on the schema, API, worker, or export modules without
  installing GPU stacks.
- Cost: every engine module carries a small amount of guard boilerplate, and
   the registry has to know which engines exist. Worth the operational
   simplicity.
- Error messages for missing engines are explicit (`"PaddleOCR is not
   available in this environment."`) instead of a stack trace from deep inside
   a third-party import.

## Alternatives rejected

- **One package per engine (`opendoc-docling`, `opendoc-paddle`).** Rejected
  for MVP: multi-repo overhead, version matrix explosion, and the engines
  share the `Element` / `BBox` contract defined in `schemas/document.py`.
- **Install everything by default.** Rejected: image blocks the common case
  (API-only deployments, CI, laptops) for a feature most users do not need.
- **Feature flags in config that silently disable engines.** Rejected: hides
  the real problem (missing dep) behind a vague "no engine available" error.
  Fail loudly at import/registration time instead.

## Upgrade path

When an engine becomes stable and widely used, promote it to a core dep and
remove the guard. The registry contract does not change.
