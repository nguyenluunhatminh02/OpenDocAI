# Contributing to OpenDoc AI

Thanks for helping improve OpenDoc AI. This file is the entry point; the
detailed guide lives at [`docs/guides/contributing.md`](docs/guides/contributing.md).

Please read the [Code of Conduct](CODE_OF_CONDUCT.md) before participating.
For security issues, **do not open a public issue** — see [SECURITY.md](SECURITY.md).

---

## 1. Set up

Requires **Python 3.12** (the package needs `>=3.11`; CI runs 3.12) and
**Node 20** for the web UI.

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -U pip
pip install -e ".[dev]"        # runtime deps + pytest/PyYAML

# Optional extras (import-guarded; pick what you need):
pip install -e ".[ocr]"        # Tesseract adapter + Pillow
pip install -e ".[ocr-easy]"   # EasyOCR (Vietnamese)
pip install -e ".[ocr-rapid]"  # RapidOCR (CPU/ONNX fallback)
pip install -e ".[ocr-paddle]" # PaddleOCR
pip install -e ".[s3]"         # S3 object store (boto3)
pip install -e ".[preprocess]" # OpenCV + NumPy deskew/denoise

cp .env.example .env   # every value has a safe default
```

Or use `make install` / `make install-web`. Run the stack with `make run-api`,
`make run-worker`, and `cd apps/web && npm run dev`. Full local setup,
architecture, and ADR list: [`docs/guides/contributing.md`](docs/guides/contributing.md).

---

## 2. Run the tests

```bash
. .venv/bin/activate
export PYTHONPATH=$PWD/python
python -m pytest -q
# or: make test
```

- The suite **must pass with only the core deps** (pydantic + pymupdf). Optional
  heavy deps (docling, paddleocr, boto3, cv2, pytesseract) must be import-guarded
  and their tests skipped with `pytest.importorskip(...)`.
- Every new module under `python/opendoc_ai/` should have a matching
  `tests/test_<module>.py`.
- **Never delete or weaken existing tests** to make a change pass.

---

## 3. Add an engine adapter

Engine adapters convert a vendor document model into the canonical schema and
must keep vendor SDK imports out of domain code.

### Document engine (implements `DocumentEngine`, `engines/base.py`)

1. Create `python/opendoc_ai/engines/<name>_engine.py`.
2. Import-guard the vendor SDK:
   ```python
   try:
       import vendor_sdk
   except ImportError:
       vendor_sdk = None

   def available() -> bool:
       return vendor_sdk is not None
   ```
3. Implement `process(source, *, document_id, processing_run_id, options=None)`
   returning a `CanonicalDocument` with `schema_version = "1.0"`. Every element
   needs a unique `id`, an `ElementType`, `text`, contiguous `reading_order`,
   a normalized `bbox` in the canonical frame (invert rotation/deskew first),
   and `provenance` with `engine` + `page_number`.
4. Add `tests/test_<name>_engine.py` using `pytest.importorskip("<vendor>")`.
5. Add a row to the `README.md` capability table and note the install command.

References: `engines/native_pdf.py` (always available, shows bbox inversion),
`engines/docling_engine.py` (optional-dep pattern).

### OCR engine (implements `OcrEngine`, `engines/ocr/base.py`)

1. Create `python/opendoc_ai/engines/ocr/<name>.py`; guard the import and
   expose `self.available: bool`.
2. Implement `recognize(png_bytes, *, language) -> OcrResult` with lines in
   **rendered-image pixel** coordinates; the pipeline converts them to page
   coordinates using the recorded DPI/rotation.
3. Register it in `engines/ocr/registry.py::_candidates()`.
4. Add tests with `pytest.importorskip`.

References: `engines/ocr/tesseract.py`, `engines/ocr/paddle.py`.

---

## 4. Conventions

- **Canonical schema** (`schemas/document.py`) is the contract.
  `schema_version` is the string `"1.0"`, never an integer.
- **One coordinate frame**: CropBox-relative, origin top-left, y down;
  `Page.width`/`Page.height` are the rotated CropBox dimensions. Adapters invert
  render/rotation/deskew transforms before writing a bbox.
- **No vendor imports in domain code.** Engines live under `engines/`, storage
  under `storage/`; the domain depends only on the Protocols.
- **UTF-8 only**; keep Vietnamese diacritics intact.

---

## 5. Pull requests

Before opening a PR:

1. Full test suite is green (`make test`).
2. Lint passes (`make lint`, ruff if installed).
3. New behaviour has tests; bug fixes include a regression test.
4. Docs updated when a public endpoint, schema field, or config var changes
   (root `README.md`, `docs/guides/api.md`, `packages/contracts/openapi.yaml`).
5. No unrelated edits, no secrets. `.gitignore` excludes `.env` except
   `.env.example`.

**Commit messages** follow [Conventional Commits](https://www.conventionalcommits.org/):

```
<type>(<scope>): <short summary>
```

Types: `feat`, `fix`, `docs`, `test`, `refactor`, `chore`, `ci`, `build`.
Scope: module or area (`engine`, `api`, `worker`, `schema`, `ui`, `docs`).

CI runs `pytest` on Python 3.12 and `npm run typecheck` on Node 20; both must
pass. A good PR is one logical change with a clear description and tests.

---

## 6. License of contributions

By submitting a pull request you agree that your contribution is licensed under
the [Apache License, Version 2.0](LICENSE), consistent with the rest of the
project. See [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) for
third-party license obligations (notably PyMuPDF's AGPL-3.0).

---

Full details, code layout, and ADR list: [`docs/guides/contributing.md`](docs/guides/contributing.md).
