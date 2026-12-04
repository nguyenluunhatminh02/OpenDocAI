# Third-Party Notices

OpenDoc AI is distributed under the Apache License, Version 2.0 (see
[`LICENSE`](LICENSE)). It depends on the third-party software and model assets
listed below. Each item remains under its own license; this file records those
obligations and is not itself a license grant.

The list is accurate as of the `0.1.0` development line. Verify before a
release: dependency licenses can change between versions, and **model weights
and datasets are licensed separately from the code that loads them**.

---

## Runtime dependencies (required)

These are already declared in [`pyproject.toml`](pyproject.toml) or are needed to
run the API/worker/DB.

| Component | License | Notes |
|---|---|---|
| **PyMuPDF** (`pymupdf`) | **AGPL-3.0** | See the WARNING below. |
| pydantic | MIT | Schema validation (`schemas/`). |
| FastAPI | MIT | Control plane (`api/app.py`). |
| Starlette (via FastAPI) | BSD-3-Clause | ASGI toolkit underlying FastAPI. |
| SQLAlchemy | MIT | ORM / DB access (`db/`). |
| pydantic-settings | MIT | `OPENDOC_*` configuration (`config.py`). |
| uvicorn | BSD-3-Clause | ASGI server for the API. |
| python-multipart | Apache-2.0 | Multipart upload parsing. |

> **WARNING — PyMuPDF is AGPL-3.0 (strong copyleft).**
> PyMuPDF is the primary PDF engine and is a hard runtime dependency
> (`pyproject.toml`: `pymupdf>=1.24`; core use in
> `python/opendoc_ai/engines/native_pdf.py`). The AGPL requires that if you
> distribute the combined work, or offer it as a network service, you make the
> complete corresponding source available under the AGPL and preserve notices.
> **If you redistribute OpenDoc AI, or run it as a hosted service, under terms
> that are incompatible with the AGPL, you must obtain a commercial PyMuPDF
> license from Artifex Software.** The Apache-2.0 license of the rest of this
> repository does not relicense PyMuPDF. Confirm the applicable PyMuPDF version's
> license before shipping.

---

## Optional runtime dependencies (import-guarded)

These are not required for the core test suite. They are only loaded when the
corresponding feature is enabled and the package is installed.

| Component | License | Used for |
|---|---|---|
| boto3 | Apache-2.0 | `storage/s3.py` S3-compatible object store. |
| pytesseract | Apache-2.0 | `engines/ocr/tesseract.py` Tesseract OCR adapter. Requires the Tesseract binary (Apache-2.0). |
| PaddleOCR | Apache-2.0 | `engines/ocr/paddle.py` PaddleOCR adapter. |
| Docling | MIT (code) | `engines/docling_engine.py` optional document engine. **Model weights and bundled datasets carry their own licenses — check each asset.** |
| opencv-python (`cv2`) | Apache-2.0 | `preprocessing/image.py` grayscale / deskew / denoise / threshold. |
| PyYAML | MIT | Benchmark / config loading. |
| Jinja2 | BSD-3-Clause | Export templating. |
| httpx | BSD-3-Clause | Test client (dev) and HTTP helpers. |

---

## Frontend dependencies (`apps/web`)

| Component | License | Used for |
|---|---|---|
| Next.js | MIT | React framework. |
| React | MIT | UI runtime. |
| React DOM | MIT | UI runtime. |
| Tailwind CSS | MIT | Styling. |
| TypeScript | Apache-2.0 | Type checking / build. |

---

## Infrastructure (Docker Compose profiles)

| Component | License | Notes |
|---|---|---|
| PostgreSQL | PostgreSQL License (permissive, BSD-like) | `postgres` profile. |
| SeaweedFS | Apache-2.0 | `s3` profile, S3-compatible store. |

> **MinIO note:** MinIO's community edition moved to AGPLv3 and source-only
> distribution. OpenDoc AI does not default to `minio/minio`; if you add MinIO,
> record the choice and its AGPLv3 obligations here before shipping.

---

## Model weights and datasets

OCR and layout models — PaddleOCR weights, Tesseract language data (e.g.
`vie`, `eng`), Docling models, and any benchmark/corpus data — are licensed
**separately** from the code in this repository. Their licenses may restrict
commercial use, redistribution, or require attribution. Consult each model card
and dataset license before use, and record the model id, weight revision or
checksum, and license for any asset you redistribute or rely on in production.

Items referenced by the benchmark plan (FUNSD, SROIE, CORD, DocVQA, PubLayNet,
PubTables-1M, OmniDocBench) are **not** bundled here; check each dataset's
license before downloading or using it.

---

## Maintaining this file

When you add or upgrade a dependency, or adopt a model/dataset, add a row with
its license and any copyleft or attribution obligation. Re-audit this file at
each release. See `OpenDoc_AI_Master_Plan.md` §8.6 and §25.1.
