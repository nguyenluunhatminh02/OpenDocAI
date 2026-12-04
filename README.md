# OpenDoc AI

Self-hosted **Document Intelligence Engine**: turn PDFs (and later images) into
structured, traceable, machine-readable documents.

> Status: **Milestone 0/1 slice** — native PDF text → canonical JSON → Markdown.
> OCR, layout, tables, async jobs and UI are not implemented yet.

## What works today

- PDF metadata inspection (page count, dimensions, SHA-256, language hint).
- Native text-layer extraction with one canonical coordinate frame.
- Canonical JSON (schema v1.0) with provenance, warnings and bbox.
- Markdown export.
- Warning for empty / low-text-coverage pages.
- Rotation handling: text bboxes are inverted from PyMuPDF's unrotated frame
  into the rotated CropBox frame, so overlays line up.

## Quick start

Requires Python ≥ 3.11. PyMuPDF and Pydantic are the only runtime deps.

```bash
python3 -m pip install -e ".[dev]"   # or: uv pip install -e ".[dev]"

# Run the demo
PYTHONPATH=python python3 -m opendoc_ai.cli parse tests/fixtures/simple.pdf \
    --json /tmp/out.json --md /tmp/out.md

# Tests
python3 -m pytest -q
```

Expected: `10 passed`.

## Project layout

```text
python/opendoc_ai/
├── schemas/        # canonical document contract (Pydantic)
├── engines/        # adapter protocol + native_pdf engine
│   └── base.py     # DocumentEngine Protocol — domain never imports vendors
├── export/         # Markdown exporter
└── cli.py          # opendoc parse ...
tests/
├── fixtures/       # deterministic PDFs (simple, rotated90, blank)
└── make_fixtures.py
docs/
├── learning-log.md # 3 lines/day: learned / blocked / next
├── errors.md       # symptom → cause → fix
└── decisions/      # ADRs
```

## Design rules enforced in code

1. **One coordinate frame.** CropBox-relative points, origin top-left, y down.
   Every bbox carries `coordinate_space` + `origin`; normalized boxes are
   denormalized with the page's rotated `width`/`height`.
2. **Adapters invert transforms before writing bbox.** Render / rotation /
   deskew / CropBox offset are undone in the adapter, not in the UI.
3. **`schema_version` is a string** (`"1.0"`), never an int.
4. **One work unit:** `processing_run_id`. `job_id` does not exist.
5. **Parse first, generate later.** No LLM in this slice.

See `OpenDoc_AI_Master_Plan.md` for the full blueprint.

## Roadmap (next slices)

| Slice | Goal | Demo |
|---|---|---|
| M1.1 | Docling adapter behind the same Protocol | same JSON shape, different engine |
| M1.2 | PDF → page image render | PNG per page + `render_dpi` set |
| M2 | Scanned Vietnamese OCR (PaddleOCR) | text + bbox per page |
| M2.1 | CER/WER on 20 samples | benchmark report |
| M3 | Async: Postgres + queue + worker | upload → 202 → poll → download |
| M4 | Layout + tables | HTML/CSV table with cells |
| M5 | Review UI | bbox overlay + correction |
