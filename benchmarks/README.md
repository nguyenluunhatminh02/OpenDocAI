# OpenDoc AI Benchmark Suite

This directory contains benchmarking tools for evaluating document intelligence
engines on text extraction accuracy.

## Overview

The benchmark suite measures how accurately different engines extract text from
documents (PDFs, images) by comparing their output against ground truth
transcriptions. Two primary metrics are used:

- **Character Error Rate (CER):** Levenshtein edit distance at the character
  level, normalized by reference length. Lower is better. CER = 0.05 means 5%
  of characters are incorrect (substitutions, insertions, or deletions).

- **Word Error Rate (WER):** Levenshtein edit distance at the word level,
  normalized by reference word count. Lower is better. WER = 0.10 means 10% of
  words are incorrect.

Both metrics are computed via `opendoc_ai.eval.metrics` (CER and WER functions).

## Methodology

### Benchmark Flow

1. **Manifest:** A JSON or JSONL file lists samples. Each sample has:
   - `id`: Unique identifier
   - `path`: Path to the document (PDF or image)
   - `ground_truth_text`: Verified reference transcription

2. **Config:** A YAML file defines which engines to test and their parameters.
   Example: `benchmarks/configs/ocr_vi.yaml` compares Vietnamese OCR engines.

3. **Runner:** `benchmarks/runner.py` loads the config and manifest, runs each
   engine over all samples, computes CER/WER, and writes reports.

4. **Reports:** JSON (detailed per-sample results) and Markdown (summary tables)
   are written to `benchmarks/reports/`.

### Metrics Computation

- **CER:** Computed as `levenshtein_distance(ref, hyp) / len(ref)`. Handles
  Vietnamese diacritics correctly (character-level, not byte-level).

- **WER:** Computed as `levenshtein_distance(ref.split(), hyp.split()) /
  len(ref.split())`. Word boundaries are determined by whitespace.

- **Aggregation:** Mean CER and WER are computed over successful samples only.
  Samples that fail (engine error, missing file) are excluded from the
  aggregate but recorded individually with an `error` field.

### Engine Resolution

Engines are resolved by name from the config. Each engine is a callable that
receives a document path (str) and returns extracted text (str). Heavy
dependencies are import-guarded:

- `native-pdf`: Uses `pymupdf` to extract text from PDF text layers (no OCR).
- `tesseract`: Uses `pytesseract` + `Pillow`. For PDFs, pages are rendered at
  configurable DPI before OCR.
- `docling`: Uses IBM's `docling` library for document conversion.
- `paddleocr`: Uses `paddleocr` with language-specific models.

If an engine's dependencies are not installed, the runner skips it and records
an error in the report.

## Dataset Licensing

Benchmark datasets must comply with their original licenses. When creating or
sharing manifests:

- **Verify licensing:** Ensure you have the right to use and distribute the
  documents and their transcriptions.
- **Attribute sources:** Include license information in the manifest or a
  separate `LICENSE` file alongside the dataset.
- **Respect restrictions:** Some datasets may be non-commercial, require
  attribution, or prohibit redistribution.

Example datasets for Vietnamese OCR:

- **VinBigData CDLA:** Vietnamese document layout analysis dataset.
  License: CC BY-NC-SA 4.0. Requires registration.

- **VLSP OCR shared tasks:** Vietnamese OCR competition datasets.
  License: Varies by year. Check VLSP website for terms.

- **Custom datasets:** Create your own by scanning documents and manually
  transcribing text. Ensure you own or have permission to use the source
  documents.

**Important:** This repository does not include benchmark datasets. You must
provide your own manifest and samples, respecting all licensing requirements.

## How to Reproduce

### Prerequisites

- Python 3.11 or higher
- `opendoc_ai` package installed (see project README)
- `pyyaml` for loading benchmark configs
- Engine-specific dependencies (optional, import-guarded):
  - `pymupdf` (for `native-pdf` engine)
  - `pytesseract` + `Pillow` + Tesseract OCR binary (for `tesseract` engine)
  - `docling` (for `docling` engine)
  - `paddleocr` (for `paddleocr` engine)

### Step 1: Prepare a Manifest

Create a JSON or JSONL file listing your samples:

```json
[
  {
    "id": "sample_001",
    "path": "datasets/samples/doc1.pdf",
    "ground_truth_text": "Cộng hòa xã hội chủ nghĩa Việt Nam\nĐộc lập - Tự do - Hạnh phúc"
  },
  {
    "id": "sample_002",
    "path": "datasets/samples/doc2.pdf",
    "ground_truth_text": "Hóa đơn giá trị gia tăng\nNgày 01 tháng 01 năm 2024"
  }
]
```

Or JSONL (one sample per line):

```jsonl
{"id": "sample_001", "path": "datasets/samples/doc1.pdf", "ground_truth_text": "..."}
{"id": "sample_002", "path": "datasets/samples/doc2.pdf", "ground_truth_text": "..."}
```

Relative paths are resolved against the manifest's directory.

### Step 2: Choose or Create a Config

Use an existing config (e.g., `benchmarks/configs/ocr_vi.yaml`) or create your
own. A minimal config:

```yaml
name: "My Benchmark"
engines:
  native-pdf: {}
  tesseract:
    language: "vie+eng"
    dpi: 300
```

### Step 3: Run the Benchmark

```bash
# Via CLI
python -m benchmarks.runner \
    --config benchmarks/configs/ocr_vi.yaml \
    --manifest datasets/manifests/vi_ocr.json

# Or via Makefile (if configs exist)
make benchmark
```

The runner will:
1. Load the config and manifest.
2. Resolve each engine (skip if dependencies are missing).
3. Run each engine over all samples.
4. Compute CER/WER for each sample.
5. Write JSON and Markdown reports to `benchmarks/reports/`.

### Step 4: Review Reports

Reports are timestamped and saved to `benchmarks/reports/`:

- `benchmark_<config_name>_<timestamp>.json`: Detailed per-sample results.
- `benchmark_<config_name>_<timestamp>.md`: Summary tables and per-engine
  breakdowns.

Each report records (Master Plan §15.5/§15.6): engine name/version and
availability, dataset identity (name, schema version, manifest SHA256),
per-document and aggregate CER/WER with p50/p95, error examples, runtime
(cold start and warm runs) and peak memory, hardware (CPU/RAM/Python/CUDA),
and a failure taxonomy. Engines with missing dependencies are marked
`skipped` with a reason; failed documents remain in the report and are
excluded from aggregates.

Example Markdown output:

```markdown
# Benchmark Report

**Config:** benchmarks/configs/ocr_vi.yaml
**Manifest:** datasets/manifests/vi_ocr.json
**Timestamp:** 2026-12-04T10:30:00+00:00

## Summary

| Engine    | Mean CER | Mean WER | Samples |
|-----------|----------|----------|---------|
| native-pdf| 0.0234   | 0.0456   | 50      |
| tesseract | 0.0789   | 0.1234   | 50      |
| docling   | 0.0345   | 0.0678   | 50      |
```

## Adding a New Engine

To add a new engine:

1. **Implement the engine callable** in `benchmarks/runner.py` under
   `resolve_engine()`. The callable must:
   - Accept a document path (str).
   - Return extracted text (str).
   - Import-guard heavy dependencies with `try/except ImportError`.

2. **Add config entry** in your YAML config:
   ```yaml
   engines:
     my_engine:
       description: "My custom engine"
       param1: "value1"
   ```

3. **Test** with a small manifest to verify the engine works.

## Troubleshooting

### Engine Import Errors

If an engine fails to import, the runner will skip it and record an error:

```
[benchmark] Running engine: tesseract
  -> ERROR: RuntimeError: tesseract engine requires pytesseract and Pillow: ...
```

Install the missing dependencies or remove the engine from the config.

### Manifest Path Errors

If a sample's `path` does not exist, the engine will raise an exception, and
the sample will be recorded with an `error` field:

```json
{
  "id": "sample_001",
  "cer": null,
  "wer": null,
  "error": "FileNotFoundError: [Errno 2] No such file or directory: '...'"
}
```

Verify that paths in the manifest are correct (relative to the manifest's
 directory, or absolute).

### Empty Manifest

If the manifest is empty or contains no valid samples, the runner will exit
with an error:

```
Error: ValueError: Manifest is empty: datasets/manifests/vi_ocr.json
```

Ensure your manifest contains at least one valid sample.

## Contributing

When adding new benchmark configs or datasets:

- **Document the dataset:** Include a README or comments explaining the source,
  licensing, and any preprocessing steps.
- **Verify ground truth:** Manually check transcriptions for accuracy. Errors
  in ground truth will skew metrics.
- **Test with a small subset:** Before running a full benchmark, test with 5-10
  samples to verify the config and manifest are correct.
- **Share results responsibly:** If publishing benchmark results, include the
  config, manifest (or a link to it), and engine versions for reproducibility.

## References

- **Levenshtein distance:** https://en.wikipedia.org/wiki/Levenshtein_distance
- **Character Error Rate:** Common metric in OCR and speech recognition.
- **Word Error Rate:** Standard metric in machine translation and ASR.
- **opendoc_ai.eval.metrics:** Source code in
  `python/opendoc_ai/eval/metrics.py`.
